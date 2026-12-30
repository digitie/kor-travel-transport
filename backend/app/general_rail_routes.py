"""TAGO 일반철도 조회 API. provider 요청·응답 검증은 기존 datagokr를 사용한다."""
import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Literal

from datagokr import AsyncTokenBucket, DataGoKrClient
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from kric import KorailPublicClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import now_utc, seconds_until_next_seoul_midnight, serialize_utc, to_seoul
from app.models import GeneralRailQuerySnapshot
from app.schemas import (
    GeneralRailCatalogResponse, GeneralRailCode, GeneralRailStation, GeneralRailStationsResponse,
    GeneralRailTimetableResponse, GeneralRailTrip, GeneralRailGuideResponse, GeneralRailGuideStation,
)
from app.services.general_rail_storage import save_general_rail
from app.services.schema_drift import provider_secrets, run_error_message


logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lookup_budget(request: Request):
    """참조 준비와 시간표가 잠금 대기·재시도까지 하나의 요청 시간을 나눠 쓴다."""
    budget = asyncio.timeout(request.app.state.settings.api_timeout_seconds)
    try:
        async with budget:
            yield
    except TimeoutError:
        if not budget.expired():
            raise
        raise HTTPException(status_code=504, detail="철도 조회 시간이 초과되었습니다. 다시 조회해 주세요.") from None


def build_general_rail_router(get_db) -> APIRouter:
    router = APIRouter(prefix="/transport/rail/general")
    # 한 API worker의 동시 cache miss를 합친다. 성공만 DB에 저장하고 403/429/파싱 실패는
    # 빈 시간표로 만들지 않는다. 다른 provider의 KRIC/버스 보호 상태는 건드리지 않는다.
    states = {name: {"lock": asyncio.Lock(), "blocked_until": None, "day": None, "attempts": 0} for name in ("tago", "guide")}
    tago_limiter = AsyncTokenBucket(max_rps=1, capacity=1)

    async def query(request, session, operation, key, response_type, fetch, *, ttl_hours, public=False):
        state = states["guide" if public else "tago"]
        saved = await session.get(GeneralRailQuerySnapshot, (operation, key))
        previous = response_type.model_validate(saved.response_json) if saved else None
        if saved and now_utc() - serialize_utc(saved.fetched_at) < timedelta(hours=ttl_hours):
            return previous
        await session.rollback()
        async with state["lock"]:
            saved = await session.get(GeneralRailQuerySnapshot, (operation, key), populate_existing=True)
            previous = response_type.model_validate(saved.response_json) if saved else None
            if saved and now_utc() - serialize_utc(saved.fetched_at) < timedelta(hours=ttl_hours):
                return previous
            await session.rollback()
            settings = request.app.state.settings
            if not public and not settings.data_go_kr_service_key:
                if previous:
                    return previous.model_copy(update={"stale": True})
                raise HTTPException(status_code=503, detail="일반철도 TAGO 제공기관 연결 설정이 없습니다.")
            now = now_utc()
            if state["day"] != to_seoul(now).date():
                state["day"], state["attempts"] = to_seoul(now).date(), 0
            blocked_until = state["blocked_until"]
            daily_cap_reached = state["attempts"] >= 96
            if blocked_until and now < blocked_until or daily_cap_reached:
                if previous:
                    return previous.model_copy(update={"stale": True})
                # 일일 상한은 다음 KST 자정에야 초기화된다. 고정 3600초를 따르면 그때까지 매시간 429를 받는다.
                waits = [1]
                if blocked_until and now < blocked_until:
                    waits.append(int((blocked_until - now).total_seconds()))
                if daily_cap_reached:
                    waits.append(seconds_until_next_seoul_midnight(now))
                raise HTTPException(status_code=429, detail="일반철도 제공기관 호출 보호 중입니다. 잠시 후 다시 조회해 주세요.", headers={"Retry-After": str(max(waits))})
            state["attempts"] += 1
            try:
                context = KorailPublicClient(timeout=settings.api_timeout_seconds) if public else DataGoKrClient(api_key=settings.data_go_kr_service_key, timeout=settings.api_timeout_seconds, max_rps=1, rate_limiter=tago_limiter)
                async with context as client:
                    response = await fetch(client)
            except HTTPException:
                raise
            except Exception as exc:
                # 원천 전체 15분 보호(대상별 캐시 아님). 형식 변경은 사라진 필드를 알 수 있게 로그에 메시지까지 남긴다.
                logger.warning("general rail provider failed: %s", run_error_message(exc, secrets=provider_secrets(settings)))
                state["blocked_until"] = now_utc() + timedelta(minutes=15)
                if previous:
                    return previous.model_copy(update={"stale": True})
                denied = getattr(exc, "status_code", None) in (401, 403)
                message = "일반철도 TAGO 접근이 거부되었습니다. 열차정보 서비스 활용 승인과 제공기관 연결 상태를 확인해 주세요." if denied else "일반철도 제공기관 응답을 확인하지 못했습니다. 잠시 후 다시 조회해 주세요."
                if public:
                    message = "코레일 공개 역 안내를 확인하지 못했습니다. 잠시 후 다시 조회해 주세요."
                raise HTTPException(status_code=502, detail=message) from None
            await save_general_rail(session, operation, key, response)
            return response

    @router.get("/catalog", response_model=GeneralRailCatalogResponse)
    async def catalog(request: Request, session: AsyncSession = Depends(get_db)):
        return await load_catalog(request, session)

    async def load_catalog(request, session):
        async def fetch(client):
            cities = await client.train.city_list()
            classes = await client.train.class_list()
            return GeneralRailCatalogResponse(fetched_at=now_utc(),
                cities=[GeneralRailCode(code=row.city_code, name=row.city_name) for row in cities.items],
                train_classes=[GeneralRailCode(code=row.grade_id, name=row.grade_name) for row in classes.items])
        return await query(request, session, "catalog", "all", GeneralRailCatalogResponse, fetch, ttl_hours=24)

    @router.get("/stations", response_model=GeneralRailStationsResponse, responses={504: {"description": "역 목록 조회 시간 초과"}})
    async def stations(request: Request, city_code: str = Query(pattern=r"^[0-9]{1,4}$"), session: AsyncSession = Depends(get_db)):
        # 기존 도시 목록이 있으면 도시별 요청마다 목록을 다시 갱신하지 않는다.
        saved = await session.get(GeneralRailQuerySnapshot, ("catalog", "all"))
        if saved:
            check_catalog(GeneralRailCatalogResponse.model_validate(saved.response_json), {city_code}, None)
            return await station_page(request, session, city_code)
        async with _lookup_budget(request):
            catalog = await load_catalog(request, session)
            check_catalog(catalog, {city_code}, None)
            return await station_page(request, session, city_code)

    def check_catalog(catalog, cities, grade):
        if cities - {row.code for row in catalog.cities}:
            raise HTTPException(status_code=422, detail="일반철도 지역 목록에서 지역을 다시 선택해 주세요.")
        if grade is not None and grade not in {row.code for row in catalog.train_classes}:
            raise HTTPException(status_code=422, detail="열차 종류 목록에서 차량을 다시 선택해 주세요.")

    async def station_page(request, session, city_code):
        async def fetch(client):
            page = await client.train.station_list(city_code=city_code, num_of_rows=1000)
            if page.total_count is None or page.total_count > len(page.items):
                raise ValueError("general rail station catalog is incomplete")
            return GeneralRailStationsResponse(fetched_at=now_utc(), city_code=city_code,
                items=[GeneralRailStation(station_id=row.station_id, station_name=row.station_name) for row in page.items])
        page = await query(request, session, "stations", city_code, GeneralRailStationsResponse, fetch, ttl_hours=24)
        if page.city_code != city_code:
            raise HTTPException(status_code=502, detail="저장된 역 목록의 지역이 선택과 다릅니다.")
        return page

    async def verify_stations(request, session, endpoints, grade):
        # query가 쓰는 잠금은 재진입할 수 없다. 시간표 잠금을 잡기 전에 도시별로 한 번씩 준비한다.
        cities = {city for _, city in endpoints if city is not None}
        if cities:
            catalog = await load_catalog(request, session)
            check_catalog(catalog, cities, grade)
            pages = {}
            for city in sorted(cities):
                pages[city] = await station_page(request, session, city)
            for station, city in endpoints:
                if city is not None and station not in {row.station_id for row in pages[city].items}:
                    raise HTTPException(status_code=404, detail="선택한 지역의 역 목록에서 출발·도착역을 다시 선택해 주세요.")
        elif grade is not None:
            saved = await session.get(GeneralRailQuerySnapshot, ("catalog", "all"))
            if not saved:
                raise HTTPException(status_code=422, detail="열차 종류 목록을 먼저 조회해 주세요.")
            check_catalog(GeneralRailCatalogResponse.model_validate(saved.response_json), set(), grade)

        # 기존 ID 전용 요청은 저장된 목록만 확인한다. 역명·지도 ID로 TAGO 역을 추정하지 않는다.
        required = {station for station, city in endpoints if city is None}
        if not required:
            return
        saved_pages = (await session.scalars(select(GeneralRailQuerySnapshot).where(
            GeneralRailQuerySnapshot.operation == "stations"))).all()
        if not saved_pages:
            raise HTTPException(status_code=404, detail="일반철도 역 목록이 준비되지 않았습니다. 지역별 역 목록을 먼저 조회해 주세요.")
        known = {row.station_id for saved in saved_pages
                 for row in GeneralRailStationsResponse.model_validate(saved.response_json).items}
        if required - known:
            raise HTTPException(status_code=404, detail="저장된 일반철도 역 목록에서 출발·도착역을 다시 선택해 주세요.")

    @router.get("/timetable", response_model=GeneralRailTimetableResponse, responses={504: {"description": "시간표 조회 시간 초과"}})
    async def timetable(request: Request, departure_station_id: str = Query(pattern=r"^[A-Za-z0-9]{1,40}$"),
        arrival_station_id: str = Query(pattern=r"^[A-Za-z0-9]{1,40}$"), service_date: date = Query(alias="date"),
        departure_city_code: str | None = Query(default=None, pattern=r"^[0-9]{1,4}$"),
        arrival_city_code: str | None = Query(default=None, pattern=r"^[0-9]{1,4}$"),
        train_grade_code: str | None = Query(default=None, pattern=r"^[A-Za-z0-9]{1,4}$"), session: AsyncSession = Depends(get_db)):
        today = to_seoul(now_utc()).date()
        if departure_station_id == arrival_station_id or not today <= service_date <= today + timedelta(days=9):
            raise HTTPException(status_code=422, detail="서로 다른 출발·도착역과 오늘부터 9일 이내 출발일을 선택해 주세요.")
        async with _lookup_budget(request):
            endpoints = ((departure_station_id, departure_city_code), (arrival_station_id, arrival_city_code))
            await verify_stations(request, session, endpoints, train_grade_code)
            return await load_timetable(request, session, departure_station_id, arrival_station_id, service_date, train_grade_code)

    async def load_timetable(request, session, departure_station_id, arrival_station_id, service_date, train_grade_code):
        key = json.dumps([departure_station_id, arrival_station_id, service_date.isoformat(), train_grade_code], separators=(",", ":"))
        async def fetch(client):
            page = await client.train.timetable_list(departure_station_id=departure_station_id,
                arrival_station_id=arrival_station_id, departure_date=service_date, train_grade_code=train_grade_code, num_of_rows=1000)
            return GeneralRailTimetableResponse(fetched_at=now_utc(), service_date=service_date,
                departure_station_id=departure_station_id, arrival_station_id=arrival_station_id,
                total=page.total_count, truncated=page.total_count is None or page.total_count > len(page.items),
                items=[GeneralRailTrip(train_number=row.train_number, grade_name=row.grade_name,
                    departure_station_name=row.dep_place_name, arrival_station_name=row.arr_place_name,
                    departure_planned_time=row.dep_planned_time, arrival_planned_time=row.arr_planned_time,
                    adult_fare=row.adult_charge) for row in page.items])
        result = await query(request, session, "timetable", key, GeneralRailTimetableResponse, fetch, ttl_hours=24)
        if (result.departure_station_id, result.arrival_station_id, result.service_date) != (
                departure_station_id, arrival_station_id, service_date):
            raise HTTPException(status_code=502, detail="저장된 시간표의 구간이나 출발일이 선택과 다릅니다.")
        return result

    @router.get("/guide", response_model=GeneralRailGuideResponse)
    async def guide(request: Request, kind: Literal["ktx", "main"] = "ktx",
        category_code: str = Query(default="", pattern=r"^[A-Za-z0-9_]{0,40}$"), session: AsyncSession = Depends(get_db)):
        if category_code:
            # 잘못된 노선·권역 코드로 provider 호출 횟수(일일 96회)를 쓰지 않게 캐시된 kind 페이지로 먼저 검증한다.
            # 캐시가 없으면 kind 페이지를 한 번 받아 저장한 뒤 검증한다.
            overview = await guide_page(request, session, kind, "")
            if category_code not in {row.code for row in overview.categories}:
                raise HTTPException(status_code=422, detail="역 안내의 노선·권역 목록에서 다시 선택해 주세요.")
        return await guide_page(request, session, kind, category_code)

    async def guide_page(request, session, kind, category_code):
        async def fetch(client):
            page = await client.get_located_category_stations(kind=kind, category_code=category_code)
            return GeneralRailGuideResponse(fetched_at=now_utc(), kind=kind, category_code=category_code,
                categories=[GeneralRailCode(code=row.code, name=row.name) for row in page.categories], total=page.total,
                items=[GeneralRailGuideStation(provider_id=row.station_sequence, station_code=row.station_code,
                    station_name=row.station_name, address=row.address, phone=row.phone,
                    longitude=row.longitude, latitude=row.latitude,
                    line_names=[category.name for category in page.categories if kind == "ktx" and category.code in row.category_codes]) for row in page.stations])
        # 이전 계약의 빈 분류 카탈로그(items=[])를 하루 더 재사용하지 않는다.
        return await query(request, session, "station_guide", json.dumps(["v2", kind, category_code]), GeneralRailGuideResponse, fetch, ttl_hours=24, public=True)
    return router
