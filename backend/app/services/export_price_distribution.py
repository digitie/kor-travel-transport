"""Map 요청 프록시용 주유소 가격 등급·지역 비교·시군구 분포(T4, ADR-013).

공개 `GET /v1/transport/fuel/price-distribution?station_id=`와 **같은 계산**(`price_distribution`)을 오피넷 자연키
(`station_key` = uni_id, 가격 이력 export와 같은 키)로 부른다. 계산·등급 규칙·응답 모양을 다시 만들지 않는다 —
본문의 `distribution`은 공개 응답 schema(`FuelPriceDistributionResponse`) 그대로라 두 경로가 어긋날 수 없다.

유종은 하나만 고른다. 주유소가 파는 **모든 유종의 시군구 등급**은 어느 유종을 고르든 `station.product_grades[]`에
들어 있고, 시군구·시도·전국 비교(`station.comparisons[]`)와 시군구 분포(`sigungu.histogram`·`quantiles`)는 고른
유종 하나에 대해서만 준다. 생략하면 휘발유(B027), 휘발유를 팔지 않으면 화면 유종 순서(경유→고급휘발유→LPG→등유)로
처음 파는 유종이다. 원천 추가 조회·저장은 없다.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.export_guard import ExportDeadlineRoute
from app.core.problems import ProblemCode, unavailable
from app.core.time_utils import now_utc, serialize_utc
from app.schemas import FuelPriceDistributionExport, FuelPriceDistributionResponse, ServiceExportMeta
from app.services.export_price_history import _response, history_statement_deadline, station_lookup_statement
from app.services.fuel_price_distribution import price_distribution
from app.services.fuel_station_filters import FuelStationFilters
from app.services.fuel_statistics import _PRODUCT_ORDER
from app.services.transport_collection import FUEL_STALE_AFTER

#: `product_code`를 생략했을 때 먼저 고르는 유종(휘발유). 팔지 않으면 `_PRODUCT_ORDER` 순으로 처음 파는 유종이다.
DEFAULT_PRODUCT_CODE = "B027"
NO_GENERATION_DETAIL = "공개된 유가 통계 세대가 없습니다."


def _fallback_product(products: list[str]) -> str | None:
    """휘발유를 팔지 않는 주유소(LPG 충전소 등)가 파는 유종 중 화면 순서로 첫 유종."""
    if not products:
        return None
    return sorted(products, key=lambda code: (_PRODUCT_ORDER.get(code, len(_PRODUCT_ORDER)), code))[0]


async def read_station_distribution(
    session: AsyncSession, station_key: str, product_code: str | None,
) -> FuelPriceDistributionExport:
    """자연키 → 주유소 1행(가격 이력 export와 같은 `station_lookup_statement`) → 공개 분포 계산."""
    station = (await session.execute(station_lookup_statement(station_key))).one_or_none()
    if station is None:
        raise HTTPException(404, "주유소 자연키를 찾을 수 없습니다.")
    # 공개 화면의 기본(필터 없음)과 같은 필터 객체라 전국 가격 색인 cache key도 같다.
    filters = FuelStationFilters()
    requested = product_code.strip() if product_code is not None else None
    body: dict[str, Any] = await price_distribution(
        session, product_code=requested or DEFAULT_PRODUCT_CODE, sido_value=None, sigungu_value=None,
        station_id=station.id, filters=filters)
    position = body.get("station")
    if requested is None and position is not None and not position["sells_product"]:
        fallback = _fallback_product(position["products"])
        if fallback is not None and fallback != DEFAULT_PRODUCT_CODE:
            body = await price_distribution(session, product_code=fallback, sido_value=None, sigungu_value=None,
                                            station_id=station.id, filters=filters)
    distribution = FuelPriceDistributionResponse.model_validate(body)
    if distribution.generated_at is None:
        # 공개 세대가 없으면 비교할 모집단이 없다. 빈 비교를 200으로 주면 Map이 "등급 없음"을 캐시한다.
        raise unavailable(ProblemCode.EXPORT_NO_HISTORY, NO_GENERATION_DETAIL)
    generated_at = serialize_utc(distribution.generated_at)
    grades = distribution.station.product_grades if distribution.station is not None else []
    return FuelPriceDistributionExport(
        meta=ServiceExportMeta(
            generated_at=now_utc(), source_collected_at=generated_at,
            source_status="stale" if now_utc() - generated_at > FUEL_STALE_AFTER else "ok",
            item_count=len(grades),
        ),
        station_key=station_key, distribution=distribution,
    )


def build_price_distribution_router(get_db: Callable[..., AsyncIterator[AsyncSession]]) -> APIRouter:
    # 상위 service router의 token/peer Depends를 그대로 상속한다. handler 전체 상한(25초)은 T2/T3/T4와 같다.
    router = APIRouter(route_class=ExportDeadlineRoute)

    @router.get(
        "/fuel-stations/{station_key}/price-distribution", response_model=FuelPriceDistributionExport,
        responses={200: {"headers": {
            "ETag": {"schema": {"type": "string"}, "description": "공개 세대·계산 결과의 weak ETag(meta.generated_at 제외)"},
            "Content-Encoding": {"schema": {"type": "string"}, "description": "요청 시 gzip 지원"},
        }}, 304: {"description": "공개 세대·계산 결과가 동일함"}, 404: {}, 503: {}},
    )
    async def price_distribution_export(
        request: Request,
        station_key: str = Path(min_length=1, max_length=80, description="오피넷 주유소 ID(uni_id). 가격 이력 export와 같은 키"),
        product_code: str | None = Query(
            default=None, min_length=1, max_length=20,
            description="비교·분포를 계산할 유종 하나(B027 휘발유, D047 경유, B034 고급휘발유, K015 LPG, C004 등유). "
                        "생략하면 B027, 휘발유를 팔지 않으면 경유→고급휘발유→LPG→등유 순으로 처음 파는 유종"),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        """주유소 자연키의 유종별 시군구 등급과 고른 유종의 시군구·시도·전국 비교·시군구 가격 분포.

        `distribution`은 공개 `/v1/transport/fuel/price-distribution?station_id=` 응답과 같은 schema·같은 계산이다.
        `distribution.station.product_grades[]`는 파는 모든 유종의 같은 시군구 안 등급이고(고른 유종이 먼저),
        `comparisons[]`(시군구·시도·전국)와 `sigungu`(histogram·quantiles)는 실제로 계산한 유종
        `distribution.product_code` 하나다. 표본이 `minimum_sample`(3) 미만인 범위는 `sufficient=false`, `grade=null`이고
        시군구 분포도 `sufficient=false`(그래프를 그리지 않는다)다 — 이것은 200이다. 고른 유종을 팔지 않으면
        `station.sells_product=false`, `price=null`, `comparisons=[]`다.
        모르는 자연키·지역 정보 없는 주유소는 404, 공개 통계 세대가 아직 없으면 503 `EXPORT_NO_HISTORY`다.
        """
        async with history_statement_deadline(session, request):
            page = await read_station_distribution(session, station_key, product_code)
        # gzip/JSON CPU 작업 중에는 DB 연결을 잡지 않는다.
        await session.rollback()
        return _response(page, request, cursor_epoch=None, cursor_revision=None)

    return router
