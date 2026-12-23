"""저장된 KRIC 노선 순서의 이웃 역을 저장된 시간표로 확인한다. 노선 수집과 시간표 수집이 함께 쓴다."""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KricRouteSnapshot, KricStationCode, KricTimetableSnapshot
from app.services.kric_route_neighbors import TrainStops, outdated_reviews, verify_neighbors

logger = logging.getLogger(__name__)

#: KRIC 권역 코드(01 수도권, 02 부산, 03 대구, 04 광주, 05 대전). 코드 파일에는 권역이 없어 운영기관으로 정한다.
OPERATOR_AREAS = {"BS": "02", "BG": "02", "DG": "03", "GJ": "04", "DJ": "05"}
#: 한국철도공사(KR) 노선 가운데 수도권이 아닌 것: 동해선, 대경선.
KORAIL_LINE_AREAS = {"K6": "02", "K7": "03"}


def metro_area(operator_code: str, line_code: str) -> str:
    if operator_code == "KR":
        return KORAIL_LINE_AREAS.get(line_code, "01")
    return OPERATOR_AREAS.get(operator_code, "01")


async def verified_stops(
    session: AsyncSession, area: str, line: str, stops: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """저장된 시간표로 이웃 역을 확인한다. 시간표는 역마다 읽어 한 노선의 정차 시각만 메모리에 둔다."""
    stations = [(row.id, row.operator_code, row.station_code, row.station_name) for row in (await session.execute(
        select(KricStationCode.id, KricStationCode.operator_code, KricStationCode.station_code,
               KricStationCode.station_name)
        .where(KricStationCode.active.is_(True), KricStationCode.line_code == line))).all()
        if metro_area(row.operator_code, line) == area]
    trains = TrainStops()
    for station_id, *_ in stations:
        for day, items in (await session.execute(
                select(KricTimetableSnapshot.day_code, KricTimetableSnapshot.items_json)
                .where(KricTimetableSnapshot.station_id == station_id))).all():
            trains.add(station_id, day, items or [])
    return verify_neighbors((area, line), stops, stations, trains)


async def verify_saved_routes(
    session: AsyncSession, only: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """저장된 노선(`only`를 주면 그 (권역, 노선)만)의 이웃 역을 지금 시간표로 다시 확인해 적는다.

    KRIC을 부르지 않는다. 부르는 쪽이 `kric_lease`를 쥐고 있어야 한다. 한 노선의 확인이 실패하면 지난 결과를 그대로 두고 `unverified_routes`로 알린다.
    실패하면 session을 rollback하므로 부르는 쪽은 그 전에 읽은 행을 다시 쓰지 않는다.
    """
    verified = total = 0
    outdated: list[str] = []
    failed: list[str] = []
    for area, line in (await session.execute(
            select(KricRouteSnapshot.area_code, KricRouteSnapshot.line_code)
            .where(KricRouteSnapshot.collected_at.is_not(None))
            .order_by(KricRouteSnapshot.area_code, KricRouteSnapshot.line_code))).all():
        if only is not None and (area, line) not in only:
            continue
        try:
            row = await session.get(KricRouteSnapshot, (area, line))
            stops = await verified_stops(session, area, line, row.stops_json)
            if stops != row.stops_json:
                row.stops_json = stops
            await session.commit()
        except Exception as exc:  # noqa: BLE001 — 이웃 역 확인 하나가 이미 저장한 시간표의 수집을 실패로 만들지 않는다.
            await session.rollback()
            failed.append(f"{area}:{line}")
            logger.warning("이웃 역 확인 실패: 노선 %s:%s, %s", area, line, type(exc).__name__)
            continue
        if outdated_reviews((area, line), stops):
            outdated.append(f"{area}:{line}")
        verified, total = verified + sum(stop["next_verified"] for stop in stops), total + len(stops)
    if outdated:
        logger.warning("역 목록이 바뀌어 직접 확인한 앞뒤 역을 쓰지 않는 노선: %s", ", ".join(outdated))
    return {"verified_neighbor_count": verified, "route_stop_count": total, "outdated_review_routes": outdated,
            **({"unverified_routes": failed} if failed else {})}
