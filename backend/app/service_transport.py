"""Pinvi 서버용 교통 상태. 인증과 peer 검사를 본문 해석보다 먼저 한다."""

import asyncio
import logging
from datetime import date, timedelta
from time import monotonic
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from kortravelcommon.feature.markers import FUEL_STATION
from pydantic import AwareDatetime
from sqlalchemy.exc import SQLAlchemyError

from app import service_exports as se
from app import transport_dto as dto
from app import transport_state as state
from app.core.service_keys import cursor_keys
from app.core.time_utils import now_utc, to_seoul
from app.services.export_price_history import (
    PriceHistoryUnavailable,
    history_statement_deadline,
    read_price_history_page,
)
from app.services.ferry_service import FerryPorts, page_size, supplement, timetable
from app.services.fuel_unobserved import unobserved_stations
from app.transport_index import NearBatch, query
from app.transport_records import PRODUCTS, PRODUCT_NAMES

PortKey = Annotated[str, Path(min_length=3, max_length=161, pattern=r"^[a-z0-9_]+:[A-Za-z0-9_-]+$")]
FeatureId = Annotated[str, Path(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
logger = logging.getLogger(__name__)


def problem(request, status, code, message):
    return JSONResponse(
        dict(
            type="about:blank",
            title=code,
            status=status,
            code=code,
            detail=message,
            instance=request.scope["route"].path,
        ),
        status_code=status,
        media_type="application/problem+json",
    )


def response(request, data, size=None, cursor=None):
    elapsed = int((monotonic() - request.state.transport_start) * 1000)
    page = dict(page_size=size, next_cursor=cursor) if size else None
    return dict(data=data, meta=dict(duration_ms=elapsed, request_id=uuid4().hex, page=page))


def missing(request):
    return problem(request, 404, "NOT_FOUND", "해당 항목이 없습니다.")


async def history_block(request, session, key, args, signing_keys, timeout_ms):
    reason = None
    try:
        async with history_statement_deadline(session, request):
            read = await read_price_history_page(
                request, key, *args, session, signing_keys, statement_timeout_ms=timeout_ms
            )
    except PriceHistoryUnavailable:
        reason = "upstream_no_collection"
    except HTTPException as exc:
        if exc.status_code == 409:
            raise
        reason = {404: "upstream_not_found", 422: "request_rejected", 503: "upstream_timeout"}.get(
            exc.status_code, "upstream_unavailable"
        )
    finally:
        await se._end_snapshot(session)
    if reason:
        return dto.PriceHistoryBlock(
            status="unavailable",
            reason=reason,
            generated_at=None,
            source_collected_at=None,
            source_status=None,
            has_more=False,
            next_cursor=None,
            truncated=False,
            items=[],
        )
    page = read.page
    items = [
        dict(
            product_key=PRODUCTS.get(row.product_code, row.product_code.lower()),
            product_code=row.product_code,
            product_name=PRODUCT_NAMES.get(row.product_code),
            price=row.price,
            observed_at=row.observed_at,
            collected_at=None,
            provider_updated_at=None,
        )
        for row in page.items
    ]
    return dto.PriceHistoryBlock(
        status="available",
        reason=None,
        generated_at=page.meta.generated_at,
        source_collected_at=page.meta.source_collected_at,
        source_status=page.meta.source_status,
        has_more=page.has_more,
        truncated=page.has_more,
        next_cursor=page.next_cursor,
        items=items,
    )


def build_transport_router(settings, get_db, cache):
    signing_keys = cursor_keys(settings)

    class ServiceRoute(APIRoute):
        def get_route_handler(self):
            handle = super().get_route_handler()

            async def internal(request):
                se.require_service_access(request, settings)
                request.state.transport_start = monotonic()
                try:
                    async with asyncio.timeout(25):
                        result = await handle(request)
                        result.headers["Cache-Control"] = "private, no-store"
                        return result
                except RequestValidationError:
                    return problem(request, 422, "VALIDATION_ERROR", "조회 조건을 확인하세요.")
                except state.Missing:
                    return problem(request, 503, "TRANSPORT_STATE_NOT_LOADED", "아직 적재되지 않았습니다.")
                except HTTPException as exc:
                    if exc.status_code == 422:
                        return problem(request, 422, "VALIDATION_ERROR", "조회 조건을 확인하세요.")
                    if exc.status_code != 409:
                        raise
                    code = (
                        "TRANSPORT_PRICE_HISTORY_CURSOR_EXPIRED"
                        if self.path.endswith("/price-history")
                        else "TRANSPORT_STATE_GENERATION_EXPIRED"
                    )
                    return problem(request, 409, code, "자료가 바뀌었습니다. 처음부터 조회하세요.")
                except (
                    SQLAlchemyError,
                    TimeoutError,
                    ValueError,
                    KeyError,
                    TypeError,
                    ResponseValidationError,
                ) as exc:
                    logger.warning("교통 상태 조회 실패 %s %s", self.name, type(exc).__name__)
                    return problem(
                        request, 503, "TRANSPORT_STATE_UNAVAILABLE", "교통 상태를 조회할 수 없습니다."
                    )

            return internal

    router = APIRouter(prefix="/service/transport", route_class=ServiceRoute, tags=["교통 상태"])

    async def snapshot(session=Depends(get_db)):
        await se._begin_snapshot(session)
        try:
            yield await cache.current(session)
        finally:
            await se._end_snapshot(session)

    @router.get("/status", response_model=dto.TransportStatusResponse)
    async def transport_status(request: Request, current=Depends(snapshot)):
        return response(request, await current.status())

    def register(dataset, list_model, detail_model):
        path = "/" + dataset.replace("_", "-")

        @router.get(path, response_model=list_model, name="list_" + dataset)
        async def listing(request: Request, selection=Depends(query), current=Depends(snapshot)):
            data, cursor = await current.page(dataset, selection)
            size = selection.limit if isinstance(selection, NearBatch) else selection[0]
            return response(request, data, size, cursor)

        if dataset in (state.FUEL, state.INCIDENTS):

            @router.post(path + "/near-batch", response_model=list_model, name="near_" + dataset)
            async def near(request: Request, body: NearBatch, current=Depends(snapshot)):
                data, cursor = await current.page(dataset, body)
                return response(request, data, body.limit, cursor)

        @router.get(path + "/{feature_id}", response_model=detail_model, name="detail_" + dataset)
        async def detail(request: Request, feature_id: FeatureId, current=Depends(snapshot)):
            data = await current.detail(dataset, feature_id)
            return response(request, data) if data else missing(request)

    # `/fuel-stations/{feature_id}`보다 먼저 등록해야 상세 경로가 가로채지 않는다.
    @router.get("/fuel-stations/unobserved", response_model=dto.UnobservedFuelStationsResponse)
    async def unobserved_fuel_stations(request: Request, current=Depends(snapshot)):
        """유가 자료에 90일 넘게 나오지 않은 주유소. `items`만 숨길 대상이고 `undetermined`는 숨기지 않는다. 다시 관측되면 빠진다."""
        data = await unobserved_stations(current.session)
        for item in [*data["items"], *data["undetermined"]]:
            item["feature_id"] = FUEL_STATION.fields(item["natural_key"])["feature_id"]
        return response(request, data)

    register(state.FUEL, dto.FuelStationListResponse, dto.FuelStationDetailResponse)
    register(state.REST, dto.RestAreaListResponse, dto.RestAreaDetailResponse)
    register(state.INCIDENTS, dto.HighwayIncidentListResponse, dto.HighwayIncidentDetailResponse)
    register(state.AIR, dto.AirportListResponse, dto.AirportDetailResponse)

    ferry_ports = FerryPorts()

    async def reading(session=Depends(get_db)):
        await se._begin_snapshot(session)
        try:
            yield session
        finally:
            await se._end_snapshot(session)

    @router.get("/ferry-ports", response_model=dto.FerryPortListResponse)
    async def list_ferry_ports(request: Request, selection=Depends(query), session=Depends(reading)):
        """여객선 항구. 좌표가 없거나 원천에서 사라진 항구는 전체 목록에만 나온다.

        전체 목록은 `next_cursor`가 null일 때까지 읽는다. 다 읽은 수는 `freshness.item_count`와 같다.
        """
        found = await ferry_ports.page(session, selection)
        if found is None:
            raise state.Missing
        data, cursor = found
        return response(request, data, page_size(selection), cursor)

    @router.get("/ferry-ports/{port_key}/timetable", response_model=dto.FerryTimetableResponse)
    async def ferry_timetable(
        request: Request,
        port_key: PortKey,
        service_date: date | None = Query(None, alias="date", description="운항일(KST). 비우면 오늘이다."),
        session=Depends(reading),
    ):
        """그날의 계획 출발편과 확실한 편의 운항예보. 실제 운항·결항 결과가 아니다. 저장된 자료만 읽고 원천을 부르지 않는다."""
        today = to_seoul(now_utc()).date()
        day = service_date or today
        if not today <= day < today + timedelta(days=settings.ferry_timetable_storage_days):
            raise HTTPException(422, "저장하는 날짜 범위가 아닙니다.")
        data = await timetable(session, port_key, day)
        return response(request, data) if data else missing(request)

    @router.get("/ferry-ports/{port_key}/supplement", response_model=dto.FerrySupplementResponse)
    async def ferry_supplement(request: Request, port_key: PortKey, session=Depends(reading)):
        """항구에 들르는 항로의 기항 순서, 월별 계획과 운항, 기항지 시설. 통계와 기준 자료이며 오늘의 운항 여부가 아니다."""
        data = await supplement(session, port_key)
        return response(request, data) if data else missing(request)

    @router.get(
        "/fuel-stations/{feature_id}/price-history", response_model=dto.ServiceStationPriceHistoryResponse
    )
    async def transport_price_history(
        request: Request,
        feature_id: FeatureId,
        product_code: str | None = Query(None, min_length=1, max_length=20),
        since: AwareDatetime | None = None,
        until: AwareDatetime | None = None,
        limit: int = Query(200, ge=1, le=1000),
        cursor: str | None = Query(None, min_length=1, max_length=4096),
        current=Depends(snapshot),
    ):
        if since and until and since > until:
            raise HTTPException(422, "시작 시각이 종료 시각보다 늦습니다.")
        detail = await current.detail(state.FUEL, feature_id, history=True)
        if not detail:
            return missing(request)
        item = detail["item"]
        await se._end_snapshot(current.session)
        block = await history_block(
            request,
            current.session,
            item["natural_key"],
            (product_code, since, until, limit, cursor),
            signing_keys,
            settings.fuel_price_history_statement_timeout_ms,
        )
        data = dict(
            feature_id=feature_id,
            natural_key=item["natural_key"],
            current_prices=item["prices"],
            history=block,
            freshness=detail["freshness"],
        )
        return response(request, data, limit, block.next_cursor)

    return router
