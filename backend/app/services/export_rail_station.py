"""도시철도 역 상세 service export: 노선의 역 순서·앞뒤 역, 역 파일의 시설 표시, 편의시설 파일의 목록.

키·인증·404·ETag 관례는 역 시간표(`export_rail_timetable`)와 같다. 저장된 자료만 읽는다.

앞뒤 역은 KRIC 노선 자료의 옆 순번 역 가운데 수집이 저장된 열차 시간표로 실제 이웃임을 확인한 역이 하나일 때만 준다
(`kric_route_neighbors`). 갈라지는 역은 확인된 이웃을 모두 준다. 나머지는 이유(`status`)만 준다. 역 번호·좌표로 채우지 않는다.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

from fastapi import APIRouter, Depends, Path, Request, Response
from kric import STATION_AMENITY_DATASETS, parse_station_file_facility_states
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.export_guard import ExportDeadlineRoute
from app.core.problems import coded_not_found
from app.core.time_utils import now_utc, serialize_utc
from app.models import (
    KricRouteSnapshot, KricStationCode, RailAmenityFile, RailAmenityStation, RailStationReference, ReferenceExportState,
)
from app.schemas import (
    ExportRailAmenity, ExportRailAmenityItem, ExportRailNeighbor, ExportRailRoute, ExportRailRouteStop, ExportRailRoutes, ExportRailStationFacility,
    RailStationDetailExport, ServiceExportMeta,
)
from app.services.export_price_history import _response, history_statement_deadline
from app.services.export_rail_timetable import (
    KRIC_FILE_SCOPE, RAIL_REFERENCE_KIND, RAIL_STATION_NOT_FOUND, RailStationMissing, published_station,
)
from app.services.kric_route_collection import route_age_stale
from app.services.kric_route_neighbors import match_stations
from app.services.kric_route_verification import metro_area

RAIL_STATION_DETAIL_UNSUPPORTED = "RAIL_STATION_DETAIL_UNSUPPORTED"
_NOT_FOUND_DETAILS = {
    RAIL_STATION_NOT_FOUND: "철도역 export 키를 찾을 수 없습니다.",
    RAIL_STATION_DETAIL_UNSUPPORTED: "일반철도·KTX 역은 노선 순서와 시설 자료가 없습니다.",
}
TIMEOUT_DETAIL = "역 상세 조회가 제시간에 끝나지 않았습니다. 잠시 후 다시 조회하세요."


def file_facilities(raw: Mapping[str, Any]) -> list[ExportRailStationFacility]:
    return [ExportRailStationFacility(code=state.code, name=state.name, available=state.available,
                                      source_value=state.source_value)
            for state in parse_station_file_facility_states(raw)]


Code = tuple[str, str]
#: 갈림 구간에서 순번이 이어지는 (앞 역, 뒤 역)의 (운영기관, 역 코드) → 이웃임을 확인했으면 True, 근거가 없으면 None. 이웃이 아닌 짝은 없다.
Links = Mapping[tuple[Code, Code], bool | None]


def _code(stop: ExportRailRouteStop) -> Code:
    return stop.operator_code, stop.station_code


def _branch(stop: ExportRailRouteStop, there: list[ExportRailRouteStop], links: Links, ends: set[Code], step: int) -> ExportRailNeighbor:
    """갈림 구간. 이웃일 수 있는 역이 하나이고 그 역을 확인했을 때만 앞뒤 역으로 준다. 지선이 끝나는 역은 후보가 없는 쪽이 끝이다."""
    pairs = [(item, (_code(stop), _code(item)) if step > 0 else (_code(item), _code(stop))) for item in there]
    possible = [(item, links[pair]) for item, pair in pairs if pair in links]
    confirmed = [item for item, verified in possible if verified]
    if len(possible) == len(confirmed) == 1:
        return ExportRailNeighbor(status="known", stop=confirmed[0])
    if not possible and _code(stop) in ends:
        return ExportRailNeighbor(status="list_end")
    return ExportRailNeighbor(status="branched", stops=confirmed)


def _neighbor(by_sequence: Mapping[int, list[ExportRailRouteStop]], verified: set[int], links: Links, ends: set[Code],
              stop: ExportRailRouteStop, step: int) -> ExportRailNeighbor:
    sequence = stop.sequence
    there = by_sequence.get(sequence + step, [])
    if there and max(len(by_sequence[sequence]), len(there)) > 1:
        return _branch(stop, there, links, ends, step)
    if not there:
        beyond = any((other - sequence) * step > 0 for other in by_sequence)
        return ExportRailNeighbor(status="sequence_gap" if beyond else "list_end")
    if min(sequence, sequence + step) not in verified:
        return ExportRailNeighbor(status="unverified")
    return ExportRailNeighbor(status="known", stop=there[0])


def build_routes(code: KricStationCode, stops: list[dict[str, Any]],
                 stations: list[tuple[KricStationCode, str | None]]) -> list[ExportRailRoute]:
    """이 역이 든 노선만 만든다. `stations`는 같은 노선의 (공식 역 코드, 철도역 키)이고, 내보내지 않는 역은 키가 None이다."""
    matched = match_stations(stops, [(row.operator_code, row.station_code, row.station_name) for row, _ in stations])
    grouped: dict[str, list[tuple[dict[str, Any], set[int]]]] = defaultdict(list)
    for stop, numbers in zip(stops, matched, strict=True):
        grouped[stop["route_code"]].append((stop, numbers))
    routes = []
    for route_code, found in grouped.items():
        rows = [row for row, _ in found]
        mine = [row for row, numbers in found if any(stations[number][0].id == code.id for number in numbers)]
        if not mine:
            continue
        by_sequence: dict[int, list[ExportRailRouteStop]] = defaultdict(list)
        items = []
        for row, numbers in sorted(found, key=lambda item: item[0]["sequence"]):
            keys = {key for number in numbers if (key := stations[number][1])}
            item = ExportRailRouteStop(
                sequence=row["sequence"], operator_code=row["operator_code"], station_code=row["station_code"],
                station_name=row["station_name"], identity_key=keys.pop() if len(keys) == 1 else None)
            by_sequence[item.sequence].append(item)
            items.append(item)
        verified = {row["sequence"] for row in rows if row.get("next_verified")}
        links = {((row["operator_code"], row["station_code"]), (link["operator_code"], link["station_code"])): link["verified"]
                 for row in rows for link in row.get("next_links") or ()}
        ends = {(row["operator_code"], row["station_code"]) for row in rows if row.get("branch_end")}
        # 한 노선에 같은 역이 여러 순번으로 나오면 어느 쪽이 앞뒤인지 정할 수 없다.
        sequence = mine[0]["sequence"] if len({row["sequence"] for row in mine}) == 1 else None
        here = next((item for item in items if item.sequence == sequence
                     and _code(item) == (mine[0]["operator_code"], mine[0]["station_code"])), None)
        unclear = ExportRailNeighbor(status="branched")
        routes.append(ExportRailRoute(
            route_code=route_code, route_name=rows[0]["route_name"], station_sequence=sequence,
            has_branches=any(len(group) > 1 for group in by_sequence.values()),
            previous=unclear if here is None else _neighbor(by_sequence, verified, links, ends, here, -1),
            next=unclear if here is None else _neighbor(by_sequence, verified, links, ends, here, 1),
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
    # 내보내지 않는 역도 넣는다. 이름으로 찾을 때 같은 이름이 더 있는지 알아야 한다.
    stations = [(station, key if station.rail_station_id in published else None) for station, key in (await session.execute(
        select(KricStationCode, RailStationReference.identity_key)
        .outerjoin(RailStationReference, RailStationReference.id == KricStationCode.rail_station_id)
        .where(KricStationCode.line_code == code.line_code, KricStationCode.active.is_(True)))).all()]
    routes = build_routes(code, saved.stops_json or [], stations)
    return ExportRailRoutes(
        status="stored" if routes else "not_listed", collected_at=serialize_utc(saved.collected_at),
        stale=route_age_stale(saved.collected_at, now_utc()), routes=routes, **attempt)


async def _amenities(session: AsyncSession, identity_key: str) -> list[ExportRailAmenity]:
    """시설 16개를 파일 번호 순서와 관계없이 정해진 순서로 준다. 파일에 없는 역을 "시설 없음"으로 바꾸지 않는다."""
    collected = {row.dataset_id: serialize_utc(row.collected_at) for row in (await session.execute(
        select(RailAmenityFile.dataset_id, RailAmenityFile.collected_at)
        .where(RailAmenityFile.collected_at.is_not(None)))).all()}
    mine = {row.dataset_id: row for row in (await session.scalars(
        select(RailAmenityStation).where(RailAmenityStation.identity_key == identity_key))).all()}
    amenities = []
    for dataset_id, dataset in STATION_AMENITY_DATASETS.items():
        row = mine.get(dataset_id)
        amenities.append(ExportRailAmenity(
            code=dataset.code, name=dataset.name, collected_at=collected.get(dataset_id),
            status="listed" if row is not None else "no_data" if dataset_id in collected else "not_collected",
            items=[ExportRailAmenityItem(**item) for item in row.items_json] if row is not None else [],
            reference_date=row.reference_date if row is not None else None))
    return amenities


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
        amenities=await _amenities(session, identity_key),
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
        """도시철도 역의 노선별 역 순서·앞뒤 역, 역 파일의 시설 표시, 편의시설 목록.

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
