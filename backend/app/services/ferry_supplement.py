"""저장한 배편 보강 자료를 시간표와 항구에 붙인다. 기존 값은 바꾸지 않고, 확실한 것만 따로 덧붙인다."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import Text, cast, or_, select

from app.core.time_utils import serialize_utc
from app.models import MobilityRecord as Record
from app.services.ferry_forecast import port_codes, vessel_key
from app.services.ferry_specs import listed as vessel_specs
from app.services.ferry_supplement_collection import BOOKING, FACILITY, LICENSE, MONTHLY, STOPS, operated_ratio, saved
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
    supported = source == MARITIME_SOURCE and port_id in SUPPORT_PORTS
    if not departures:
        return dict(notices=[SUPPORT_NOTICE] if supported else [])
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


async def _rows(session, dataset: str, *conditions) -> list[dict[str, Any]]:
    return list(await session.scalars(select(Record.payload).where(Record.dataset == dataset, *conditions).order_by(Record.ordinal)))


async def _received(session, dataset: str) -> datetime | None:
    at = await session.scalar(select(Record.collected_at).where(Record.dataset == dataset, Record.ordinal == 0))
    return serialize_utc(at) if at else None


async def _latest_statistics(session, scope: str) -> tuple[str | None, datetime | None]:
    """한쪽 통계의 가장 최근 달과 실제로 받은 시각. 한쪽은 최근 달부터, 한 번에 받은 것끼리 저장되어 있다."""
    found = (await session.execute(select(Record.payload, Record.collected_at).where(
        Record.dataset == MONTHLY, Record.match_key.startswith(f"{scope}:")).order_by(Record.ordinal).limit(1))).first()
    return (found[0]["month"], _monthly_at(*found)) if found else (None, None)


def _monthly_at(row: dict[str, Any], stored: datetime) -> datetime:
    return datetime.fromisoformat(row["collected_at"]) if row.get("collected_at") else serialize_utc(stored)


def _sum(values: list[int | None]) -> int | None:
    return None if None in values else sum(values)


def _by_month(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """한 항구의 기항지 코드가 둘이면 같은 달을 더해 한 줄로 만든다. 한쪽 값을 모르면 합도 모른다."""
    months: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        months.setdefault(row["month"], []).append(row)
    merged = []
    for month, same in sorted(months.items(), reverse=True):
        if len(same) > 1:
            code = "+".join(sorted(row["code"] for row in same))
            counts = {name: _sum([row[name] for row in same]) for name in ("planned_sailings", "operated_sailings", "weather_cancellations")}
            same = [{**same[0], "collected_at": min(row["collected_at"] for row in same), "provider_id": f"{same[0]['scope']}:{code}:{month}", "code": code, **counts,
                     "operated_ratio": operated_ratio(counts["planned_sailings"], counts["operated_sailings"])}]
        merged += same
    return merged


async def port_supplement(session, source: str, port_id: str) -> dict[str, Any]:
    """항구 하나의 기항 항로, 월별 운항, 시설. KOMSA 기항지 코드로 잇고, 코드가 없는 시설은 항로와 항구 이름이 모두 같을 때만 잇는다.

    통계가 수천 줄이라 이 항구의 행만 DB에서 골라 읽는다.
    """
    codes = port_codes(source, port_id)
    text = cast(Record.payload, Text)
    stops = await _rows(session, STOPS, or_(*(text.contains(f'"{code}"', autoescape=True) for code in codes))) if codes else []
    routes: dict[str, dict[str, Any]] = {}
    names = set()
    for row in stops:
        here = {stop["port_name"] for stop in row["stops"] if stop["port_code"] in codes}
        if not here:
            continue
        names |= {(route, name) for route in (row["name"], row["licensed_route_name"]) for name in here}
        # 통계의 항로코드는 면허항로 코드다. 면허 하나에 운항항로가 수십 개라 면허로 묶는다.
        route = routes.setdefault(row["licensed_route_code"], dict(
            source=row["source"], licensed_route_code=row["licensed_route_code"], licensed_route_name=row["licensed_route_name"],
            recently_operated=None, monthly=[], services=[]))
        # 요일이나 시각만 달라 기항 순서가 같은 운항항로는 한 번만 준다.
        if all(service["stops"] != row["stops"] for service in route["services"]):
            route["services"].append(dict(name=row["name"], operating_route_code=row["operating_route_code"], stops=row["stops"]))
    monthly = []
    if codes:
        keys = [f"port:{code}" for code in codes] + [f"route:{code}" for code in routes]
        for payload, stored in await session.execute(select(Record.payload, Record.collected_at).where(
                Record.dataset == MONTHLY, Record.match_key.in_(keys)).order_by(Record.ordinal)):
            row = {**payload, "collected_at": _monthly_at(payload, stored)}
            if row["scope"] == "port":
                monthly.append(row)
                continue
            route = routes[row["code"]]
            route["monthly"].append(row)
            # 통계에 없다고 쉬는 항로라고는 말할 수 없어 나머지는 비운다.
            route["recently_operated"] = route["recently_operated"] or bool(row["operated_sailings"]) or None
    facilities = await _rows(session, FACILITY, Record.payload["name"].as_string().in_({name for _, name in names})) if names else []
    latest = {scope: await _latest_statistics(session, scope) for scope in ("port", "route")}
    return dict(
        routes=sorted(routes.values(), key=lambda route: not route["recently_operated"]), monthly=_by_month(monthly),
        latest_month={scope: month for scope, (month, _) in latest.items()},
        facilities=[row for row in facilities if (row["route_name"], row["name"]) in names],
        collected_at=dict(routes=await _received(session, STOPS), port_monthly=latest["port"][1], route_monthly=latest["route"][1],
                          facilities=await _received(session, FACILITY)))
