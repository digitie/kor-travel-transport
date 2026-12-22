"""도시철도 역 상세 service export: 노선의 역 순서·앞뒤 역과 역 파일의 시설 표시.

키·인증·404·ETag 관례는 역 시간표(`export_rail_timetable`)와 같다. 저장된 자료만 읽는다.

앞뒤 역은 KRIC 노선 자료의 순번만 쓴다. 원천은 지선을 한 노선 안에 같은 순번으로 섞어 주므로, 현재 역과 옆 순번이 각각
한 역일 때만 앞뒤로 인정하고 나머지는 이유(`status`)만 준다. 역 번호·좌표·시간표로 채우지 않는다.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

from fastapi import APIRouter, Depends, Path, Request, Response
from kric import parse_station_file_facilities
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.export_guard import ExportDeadlineRoute
from app.core.problems import coded_not_found
from app.core.time_utils import now_utc, serialize_utc
from app.models import KricRouteSnapshot, KricStationCode, RailStationReference, ReferenceExportState
from app.schemas import (
    ExportRailNeighbor, ExportRailRoute, ExportRailRouteStop, ExportRailRoutes, ExportRailStationFacility,
    RailStationDetailExport, ServiceExportMeta,
)
from app.services.export_price_history import _response, history_statement_deadline
from app.services.export_rail_timetable import (
    KRIC_FILE_SCOPE, RAIL_REFERENCE_KIND, RAIL_STATION_NOT_FOUND, RailStationMissing, published_station,
)
from app.services.kric_route_collection import metro_area, route_age_stale

RAIL_STATION_DETAIL_UNSUPPORTED = "RAIL_STATION_DETAIL_UNSUPPORTED"
_NOT_FOUND_DETAILS = {
    RAIL_STATION_NOT_FOUND: "철도역 export 키를 찾을 수 없습니다.",
    RAIL_STATION_DETAIL_UNSUPPORTED: "일반철도·KTX 역은 노선 순서와 시설 자료가 없습니다.",
}
TIMEOUT_DETAIL = "역 상세 조회가 제시간에 끝나지 않았습니다. 잠시 후 다시 조회하세요."
#: 순번은 이어지지만 실제로는 이웃이 아닌 (운영기관, 노선, 앞 역, 뒤 역). 6호선 응암 순환은 구산 다음이 응암이고 새절은 응암
#: 다음이다. 원천은 응암을 한 번만 싣는다(2026-12-22 실응답).
NOT_ADJACENT = frozenset({("S1", "6", "2616", "2617")})
#: 역 파일(dataset 1294)의 시설 열: 응답 코드, 라이브러리가 쓰는 시설명, 원본 열 이름.
FILE_FACILITIES = (
    ("transfer", "환승 가능", "환승역 여부"),
    ("lost_and_found", "유실물 취급", "유실물 취급여부"),
    ("safety_step", "안전발판", "안전발판 유무"),
    ("screen_door", "스크린도어", "스크린도어 설치유무"),
    ("platform_connection", "승강장 연결", "승강장 연결여부"),
)
#: 원천이 없다고 명시한 값. 빈칸과 뜻이 확인되지 않은 표기는 모름(null)이다.
FILE_ABSENT = frozenset({"없음", "불가능"})


def file_facilities(raw: Mapping[str, Any]) -> list[ExportRailStationFacility]:
    present = set(parse_station_file_facilities(raw))
    items = []
    for code, label, column in FILE_FACILITIES:
        value = str(raw.get(column) or "").strip() or None
        items.append(ExportRailStationFacility(
            code=code, name=label, source_value=value,
            available=True if label in present else False if value in FILE_ABSENT else None))
    return items


def _same_station(stop: Mapping[str, Any], operator: str, code: str, name: str | None) -> bool:
    """같은 원천의 두 자료가 앞자리 0만 다르게 적은 역 코드(부산 `0119`·`119`)는 역 이름까지 같을 때만 같은 역이다."""
    if stop["operator_code"] != operator:
        return False
    return stop["station_code"] == code or (
        stop["station_code"].lstrip("0") == code.lstrip("0") and stop["station_name"] == name)


def _neighbor(by_sequence: Mapping[int, list[ExportRailRouteStop]], line: str, sequence: int, step: int,
              ) -> ExportRailNeighbor:
    here, there = by_sequence[sequence], by_sequence.get(sequence + step, [])
    if len(here) > 1 or len(there) > 1:
        return ExportRailNeighbor(status="branched")
    if not there:
        beyond = any((other - sequence) * step > 0 for other in by_sequence)
        return ExportRailNeighbor(status="sequence_gap" if beyond else "list_end")
    first, second = (here[0], there[0]) if step > 0 else (there[0], here[0])
    if (first.operator_code, line, first.station_code, second.station_code) in NOT_ADJACENT:
        return ExportRailNeighbor(status="not_adjacent")
    return ExportRailNeighbor(status="known", stop=there[0])


def build_routes(code: KricStationCode, stops: list[dict[str, Any]],
                 stations: list[tuple[KricStationCode, str]]) -> list[ExportRailRoute]:
    """이 역이 든 노선만 만든다. `stations`는 같은 노선의 (공식 역 코드, 내보내는 철도역 키)다."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for stop in stops:
        grouped[stop["route_code"]].append(stop)
    routes = []
    for route_code, rows in grouped.items():
        mine = [row for row in rows if _same_station(row, code.operator_code, code.station_code, code.station_name)]
        if not mine:
            continue
        by_sequence: dict[int, list[ExportRailRouteStop]] = defaultdict(list)
        items = []
        for row in sorted(rows, key=lambda row: row["sequence"]):
            keys = {key for station, key in stations
                    if _same_station(row, station.operator_code, station.station_code, station.station_name)}
            item = ExportRailRouteStop(
                sequence=row["sequence"], operator_code=row["operator_code"], station_code=row["station_code"],
                station_name=row["station_name"], identity_key=keys.pop() if len(keys) == 1 else None)
            by_sequence[item.sequence].append(item)
            items.append(item)
        sequences = {row["sequence"] for row in mine}
        # 한 노선에 같은 역이 여러 순번으로 나오면 어느 쪽이 앞뒤인지 정할 수 없다.
        sequence = sequences.pop() if len(sequences) == 1 else None
        unclear = ExportRailNeighbor(status="branched")
        routes.append(ExportRailRoute(
            route_code=route_code, route_name=rows[0]["route_name"], station_sequence=sequence,
            has_branches=any(len(group) > 1 for group in by_sequence.values()),
            previous=unclear if sequence is None else _neighbor(by_sequence, code.line_code, sequence, -1),
            next=unclear if sequence is None else _neighbor(by_sequence, code.line_code, sequence, 1),
            stops=items))
    return routes


async def _routes(session: AsyncSession, place: RailStationReference) -> ExportRailRoutes:
    code = await session.scalar(select(KricStationCode).where(
        KricStationCode.rail_station_id == place.id, KricStationCode.active.is_(True)))
    if code is None:
        return ExportRailRoutes(status="unlinked")
    saved = await session.get(KricRouteSnapshot, (metro_area(code.operator_code, code.line_code), code.line_code))
    if saved is None:
        return ExportRailRoutes(status="not_collected")
    attempt = {"collection_status": saved.outcome, "last_attempt_at": serialize_utc(saved.attempted_at)}
    if saved.collected_at is None:
        return ExportRailRoutes(status="no_data" if saved.outcome == "no_data" else "not_collected", **attempt)
    head = await session.get(ReferenceExportState, (RAIL_REFERENCE_KIND, KRIC_FILE_SCOPE))
    published = set(head.member_ids or ()) if head is not None else set()
    stations = [(station, key) for station, key in (await session.execute(
        select(KricStationCode, RailStationReference.identity_key)
        .join(RailStationReference, RailStationReference.id == KricStationCode.rail_station_id)
        .where(KricStationCode.line_code == code.line_code, KricStationCode.active.is_(True)))).all()
        if station.rail_station_id in published]
    routes = build_routes(code, saved.stops_json or [], stations)
    return ExportRailRoutes(
        status="stored" if routes else "not_listed", collected_at=serialize_utc(saved.collected_at),
        stale=route_age_stale(saved.collected_at, now_utc()), routes=routes, **attempt)


async def read_station_detail(session: AsyncSession, identity_key: str) -> RailStationDetailExport:
    place = await published_station(session, identity_key, unsupported=RAIL_STATION_DETAIL_UNSUPPORTED)
    routes = await _routes(session, place)
    return RailStationDetailExport(
        meta=ServiceExportMeta(
            generated_at=now_utc(), source_collected_at=routes.collected_at,
            source_status="stale" if routes.stale else "ok",
            item_count=sum(len(route.stops) for route in routes.routes)),
        identity_key=identity_key, station_name=place.station_name or "이름 없는 역",
        line_name=place.operating_line_name, routes=routes,
        facilities=file_facilities(place.raw_item_json or {}),
        facilities_collected_at=serialize_utc(place.last_seen_at),
        facilities_reference_date=place.data_reference_date,
    )


def build_rail_station_detail_router(get_db: Callable[..., AsyncIterator[AsyncSession]]) -> APIRouter:
    # 상위 service router의 token/peer Depends를 그대로 상속한다.
    router = APIRouter(route_class=ExportDeadlineRoute)

    @router.get(
        "/rail-stations/{identity_key:path}/detail", response_model=RailStationDetailExport,
        responses={200: {"headers": {
            "ETag": {"schema": {"type": "string"}, "description": "본문의 weak ETag(meta.generated_at 제외)"},
            "Content-Encoding": {"schema": {"type": "string"}, "description": "요청 시 gzip 지원"},
        }}, 304: {"description": "같은 본문"}, 404: {}, 503: {}},
    )
    async def rail_station_detail_export(
        request: Request,
        identity_key: str = Path(min_length=1, max_length=400, description=(
            "`/rail-stations` export의 natural_key. URL 인코딩해서 보낸다(`|`는 그대로 둬도 된다)")),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        """도시철도 역의 노선별 역 순서·앞뒤 역과 역 파일의 시설 표시.

        404 problem의 `code`: `RAIL_STATION_NOT_FOUND`(모르는 키), `RAIL_STATION_DETAIL_UNSUPPORTED`(일반철도·KTX 키).
        노선 자료가 없으면 200이고 `routes.status`가 이유를 말한다. 문장 상한(5초) 초과는 503 `EXPORT_QUERY_TIMEOUT`.
        """
        try:
            async with history_statement_deadline(session, request, label="rail station detail", detail=TIMEOUT_DETAIL):
                page = await read_station_detail(session, identity_key)
        except RailStationMissing as exc:
            await session.rollback()
            return coded_not_found(request, exc.code, _NOT_FOUND_DETAILS[exc.code])
        await session.rollback()
        return _response(page, request, cursor_epoch=None, cursor_revision=None)

    return router
