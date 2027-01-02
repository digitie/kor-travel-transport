"""배편 보강 자료의 수집. 기항 순서와 월별 결항(KOMSA), 유도선 항로·여객선 면허·기항지 시설·울릉도 예약처(공개 파일).

`supplement_collection.collect`가 부르고 전체를 한 번에 바꾼다. 시간표와 항구에 붙이는 일은 `ferry_supplement`가 읽을 때 한다.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime
from typing import Any

from kric import DataGoKrMaritimeClient, FerryFile, FerryFileClient, KricAuthError
from kric.maritime import KomsaPagination
from sqlalchemy import select

from app.core.time_utils import SEOUL_TZ, serialize_utc
from app.models import MobilityRecord as Record
from app.services.mobility_progress import reserve_call

STOPS, MONTHLY = "ferry-stops", "ferry-monthly"
SMALL, LICENSE, FACILITY, BOOKING = "small-ferry", "ferry-license", "ferry-facility", "ferry-booking"
DATASETS = (STOPS, MONTHLY, SMALL, LICENSE, FACILITY, BOOKING)
#: 이 기관의 다른 조회에서 확인한 쪽 크기.
PAGE_SIZE = 100
MAX_PAGES = 30
#: 결항을 보여 주는 달 수. 지난달까지 열두 달이라 어느 달로 여행하든 한 번은 들어 있다.
MONTHS = 12
#: 일반인이 타는 배가 아닌 유도선 항로. 정유 부두와 연구소 배다.
RESTRICTED = ("GS칼텍스", "국방과학연구소")
#: 유도선은 짧은 뱃길이다. 이보다 길면 단위를 잘못 적은 값으로 보고 비운다(원천에 60Km로 적힌 수십 미터 갯배가 있다).
MAX_SMALL_FERRY_KM = 50


async def saved(session, dataset: str) -> list[tuple[dict[str, Any], datetime]]:
    return [(payload, serialize_utc(at)) for payload, at in await session.execute(
        select(Record.payload, Record.collected_at).where(Record.dataset == dataset).order_by(Record.ordinal))]


async def _pages(factory, operation: str, limit: int, call, **params) -> list[Any]:
    pagination, rows = KomsaPagination(), []
    for page_no in range(1, MAX_PAGES + 1):
        await reserve_call(factory, operation, limit)
        rows += await call(page_no=page_no, num_of_rows=PAGE_SIZE, pagination=pagination, **params)
        if pagination.complete:
            return rows
    raise ValueError("KOMSA 쪽이 너무 많습니다.")


async def route_stops(factory, client: DataGoKrMaritimeClient, limit: int) -> list[dict[str, Any]]:
    """운항항로마다 기항지 순서와 방향별 정차 여부."""
    routes: dict[str, dict[str, Any]] = {}
    for row in await _pages(factory, "komsa/oprt-line-info-v2", limit, client.get_ferry_route_stops):
        if row.stop_order is None:
            raise ValueError("기항지 순번을 읽지 못했습니다.")
        key = f"{row.licensed_route_code or ''}:{row.operating_route_code}"
        route = routes.setdefault(key, dict(
            provider_id=key, source="15157337", name=row.operating_route_name, licensed_route_name=row.licensed_route_name,
            operating_route_code=row.operating_route_code, licensed_route_code=row.licensed_route_code, stops=[]))
        route["stops"].append(dict(
            order=row.stop_order, port_code=row.port_code, port_name=row.port_name,
            stops_forward=row.stops_forward, stops_reverse=row.stops_reverse))
    for route in routes.values():
        route["stops"].sort(key=lambda stop: stop["order"])
    return list(routes.values())


def past_months(day: date) -> list[str]:
    last = day.year * 12 + day.month - 2
    return [f"{index // 12}{index % 12 + 1:02d}" for index in range(last, last - MONTHS, -1)]


def cancellation_rate(planned: int | None, operated: int | None) -> float | None:
    """계획한 편 가운데 뜨지 않은 비율. 증편으로 운항이 더 많거나 계획이 없으면 알 수 없다."""
    if not planned or operated is None or operated > planned:
        return None
    return round((planned - operated) / planned, 4)


async def _months(factory, scope: str, api: str, operation: str, limit: int, call, months: list[str], read) -> tuple[list[dict[str, Any]], list[str]]:
    """한쪽 통계의 모든 달과 행이 없던 달. `read`는 행에서 코드와 달을 꺼낸다."""
    items, empty = [], []
    for month in months:
        rows = await _pages(factory, operation, limit, call, month=month)
        if not rows:
            empty.append(month)
        for row in rows:
            code, found = read(row)
            if found != month:
                raise ValueError("묻지 않은 달의 운항통계입니다.")
            items.append(dict(
                provider_id=f"{scope}:{code}:{month}", source=api, scope=scope, code=code, month=month,
                planned_sailings=row.planned_sailings, operated_sailings=row.operated_sailings,
                cancellation_rate=cancellation_rate(row.planned_sailings, row.operated_sailings),
                weather_cancellations=row.weather_cancellations, passengers=row.passengers))
    if len({item["provider_id"] for item in items}) != len(items):
        raise ValueError("같은 코드와 달이 두 번 있습니다.")
    return items, empty


async def monthly(factory, client: DataGoKrMaritimeClient, at: datetime, limit: int, report: dict[str, Any]) -> list[dict[str, Any]]:
    """출발기항지와 항로의 지난 열두 달 계획과 운항. 아직 나오지 않은 달은 비어 있을 수 있다.

    활용 신청이 둘로 나뉘어 있어 한쪽만 열려도 그쪽은 저장한다. 전에 받은 적이 있는 쪽이 거절되면 그 자료를 지우지 않도록 실패로 남긴다.
    """
    async with factory() as session:
        before = {row["scope"] for row, _ in await saved(session, MONTHLY)}
    months, items, refused = past_months(at.astimezone(SEOUL_TZ).date()), [], None
    for scope, api, operation, call, read in (
        ("port", "15142310", "komsa/monthly-dpt-pt-stts", client.get_ferry_port_monthly_statistics,
         lambda row: (row.departure_port_code, row.departure_month)),
        ("route", "15142313", "komsa/monthly-route-pt-oprt-stts", client.get_ferry_route_monthly_statistics,
         lambda row: (row.route_code, row.month)),
    ):
        try:
            found, empty = await _months(factory, scope, api, operation, limit, call, months, read)
        except KricAuthError as error:
            if scope in before:
                raise ValueError("받아 오던 운항통계가 거절됐습니다.") from None
            refused = error
            report[f"{scope}_statistics"] = "신청 필요"
            continue
        items += found
        if empty:
            report[f"{scope}_empty_months"] = ", ".join(empty)
    if refused is not None and not items:
        raise refused
    return items


def _file_items(file: FerryFile, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    reference = file.reference_date.isoformat() if file.reference_date else None
    return [dict(provider_id=str(index), source=file.data_go_id, reference_date=reference, **row) for index, row in enumerate(rows)]


async def small_ferries(client: FerryFileClient, report: dict[str, Any]) -> list[dict[str, Any]]:
    file = await client.small_ferry_routes()
    rows = [asdict(row) for row in file.rows if not any(word in row.name for word in RESTRICTED)]
    for row in rows:
        if (row["distance_km"] or 0) > MAX_SMALL_FERRY_KM:
            row["distance_km"] = None
    report["restricted"] = len(file.rows) - len(rows)
    return _file_items(file, rows)


def _named(row: Any, name: str) -> dict[str, Any]:
    """검색과 표시에 쓰는 `name`으로 이름 열을 옮긴다."""
    values = asdict(row)
    return {"name": values.pop(name), **values}


async def licenses(client: FerryFileClient) -> list[dict[str, Any]]:
    file = await client.ferry_licenses()
    return _file_items(file, [
        {**_named(row, "vessel_name"), "launched_on": row.launched_on.isoformat() if row.launched_on else None} for row in file.rows])


async def facilities(client: FerryFileClient) -> list[dict[str, Any]]:
    file = await client.ferry_port_facilities()
    return _file_items(file, [
        {**_named(row, "port_name"), "vessel_names": list(row.vessel_names)} for row in file.rows if row.port_name])


async def bookings(client: FerryFileClient) -> list[dict[str, Any]]:
    file = await client.ulleung_ferries()
    return _file_items(file, [{**_named(row, "vessel_name"), "booking_url": booking_url(row.booking_site)} for row in file.rows])


def booking_url(site: str | None) -> str | None:
    """원천은 호스트 이름만 적는다. https 인증서가 맞지 않는 곳이 있어 http로 잇고 나머지는 그 사이트가 옮긴다."""
    host = (site or "").removeprefix("https://").removeprefix("http://").rstrip("/")
    return f"http://{host}" if host and host.isascii() and "." in host and not set(host) & set(" /@?#") else None
