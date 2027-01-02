"""저장한 배편 보강 자료를 시간표와 항구에 붙인다. 기존 값은 바꾸지 않고, 확실한 것만 따로 덧붙인다."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from app.services.ferry_forecast import port_codes, vessel_key
from app.services.ferry_specs import listed as vessel_specs
from app.services.ferry_supplement_collection import BOOKING, FACILITY, LICENSE, MONTHLY, STOPS, saved
from app.services.rail_maritime_collection import MARITIME_SOURCE, port_table

#: 인천시 여객선 운임 지원(바다패스)의 공식 안내. 금액과 자격은 해마다 바뀌어 옮기지 않는다.
SUPPORT_NOTICE = dict(
    title="인천 바다패스(여객선 운임 지원) 안내", provider="인천광역시", url="https://www.incheon.go.kr/ocean/OC030801",
    checked_on=date(2027, 1, 2))
#: 안내에 적힌 대상 섬의 항구. 이 항구에서 떠나거나 이 항구로 가는 편에만 안내를 붙인다.
SUPPORT_PORTS = {key: row["port_name"] for key, row in port_table("ferry_support_ports.csv").items()}
SUPPORT_NAMES = frozenset(SUPPORT_PORTS.values())


async def mark_current(session, items: list[dict[str, Any]]) -> None:
    """면허의 배가 지금도 다니는지. 예보나 운항상태에 나온 배와 선박번호가 같을 때만 True이고, 그 밖은 모른다(null)."""
    current = {spec.get("vessel_number") for spec in await vessel_specs(session)} - {None}
    for item in items:
        item["in_service"] = True if item["vessel_number"] in current else None


async def annotate(session, source: str, port_id: str, port_name: str, departures: list[dict[str, Any]]) -> dict[str, Any]:
    """시간표의 출발편에 실을 수 있는 차량 대수와 예약처를 더하고, 이 시간표에 붙일 안내를 준다. 모르면 null이다."""
    capacities: dict[str, set[int]] = {}
    for row, _ in await saved(session, LICENSE):
        if row["vehicle_capacity"] is not None:
            capacities.setdefault(row["vessel_number"], set()).add(row["vehicle_capacity"])
    numbers: dict[str, set[str | None]] = {}
    for spec in await vessel_specs(session):
        numbers.setdefault(vessel_key(spec.get("vessel_name")), set()).add(spec.get("vessel_number"))
    sites: dict[str, set[str]] = {}
    for row, _ in await saved(session, BOOKING):
        if row["booking_url"]:
            sites.setdefault(vessel_key(row["name"]), set()).add(row["booking_url"])

    supported = source == MARITIME_SOURCE and port_id in SUPPORT_PORTS
    for row in departures:
        key, places = vessel_key(row["vessel_name"]), [port_name, *(place["port_name"] for place in row["destinations"])]
        number = _only(numbers.get(key))
        row["vehicle_capacity"] = _only(capacities.get(number)) if number else None
        # 배 이름이 같아도 울릉도와 독도를 오가는 편이 아니면 다른 배다.
        row["booking_url"] = _only(sites.get(key)) if any(name in place for place in places for name in ("울릉", "독도")) else None
        supported = supported or source == MARITIME_SOURCE and not SUPPORT_NAMES.isdisjoint(places)
    return dict(notices=[SUPPORT_NOTICE] if supported else [])


def _only(values: set | None) -> Any:
    return next(iter(values)) if values and len(values) == 1 else None


async def port_supplement(session, source: str, port_id: str) -> dict[str, Any]:
    """항구 하나의 기항 항로, 월별 결항, 시설. KOMSA 기항지 코드로 잇고, 코드가 없는 시설은 항로와 항구 이름이 모두 같을 때만 잇는다."""
    codes = port_codes(source, port_id)
    every = await saved(session, STOPS)
    routes = [(row, at) for row, at in every if any(stop["port_code"] in codes for stop in row["stops"])]
    statistics = await saved(session, MONTHLY)
    months = [(row, at) for row, at in statistics if row["scope"] == "port" and row["code"] in codes]
    by_route: dict[str, list[dict[str, Any]]] = {}
    for row, _ in statistics:
        if row["scope"] == "route":
            for provider_id in _route_ids(row["code"], [route for route, _ in every]):
                by_route.setdefault(provider_id, []).append(row)
    names = {(route, stop["port_name"]) for row, _ in routes for stop in row["stops"] if stop["port_code"] in codes
             for route in (row["name"], row["licensed_route_name"])}
    found = [(row, at) for row, at in await saved(session, FACILITY) if (row["route_name"], row["name"]) in names]
    return dict(
        routes=[{**row, "monthly": by_route.get(row["provider_id"], [])} for row, _ in routes],
        monthly=[row for row, _ in months], facilities=[row for row, _ in found],
        collected_at=dict(routes=_latest(routes), monthly=_latest(months), facilities=_latest(found)))


def _route_ids(code: str, routes: list[dict[str, Any]]) -> set[str]:
    """통계의 항로코드가 가리키는 항로. 운항항로인지 면허항로인지 명세에 없어 두 뜻이 다른 항로를 가리키면 잇지 않는다."""
    operating, licensed = ({route["provider_id"] for route in routes if route[key] == code}
                           for key in ("operating_route_code", "licensed_route_code"))
    return operating | licensed if not operating or not licensed or operating == licensed else set()


def _latest(rows: list[tuple[dict[str, Any], datetime]]) -> datetime | None:
    return rows[0][1] if rows else None
