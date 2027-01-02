"""배편 보강 자료의 수집. 기항 순서와 월별 운항(KOMSA), 유도선 항로·여객선 면허·기항지 시설·울릉도 예약처(공개 파일).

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
#: 서비스 키 없이 받는 공개 파일.
FILES = (SMALL, LICENSE, FACILITY, BOOKING)
DATASETS = (STOPS, MONTHLY, *FILES)
PAGE_SIZE = 100
#: 운항노선은 7,800줄쯤이라 크게 받는다. 2027-01-02에 이 크기로 모두 받았다.
STOPS_PAGE_SIZE = 500
MAX_PAGES = 30
#: 보여 줄 달 수. 자료가 있는 달만 세어 어느 달로 여행하든 견줄 값이 있게 한다.
MONTHS = 12
#: 거꾸로 찾아볼 달 수. 2027-01-02에 항구 통계는 2025-09까지만, 항로 통계는 2026-12까지 있었다.
LOOKBACK_MONTHS = 24
#: 일반인이 타는 배가 아닌 유도선 항로. 정유 부두와 연구소 배다.
RESTRICTED = ("GS칼텍스", "국방과학연구소")
#: 유도선은 짧은 뱃길이다. 이보다 길면 단위를 잘못 적은 값으로 보고 비운다(원천에 60Km로 적힌 수십 미터 갯배가 있다).
MAX_SMALL_FERRY_KM = 50


async def saved(session, dataset: str) -> list[tuple[dict[str, Any], datetime]]:
    return [(payload, serialize_utc(at)) for payload, at in await session.execute(
        select(Record.payload, Record.collected_at).where(Record.dataset == dataset).order_by(Record.ordinal))]


async def _pages(factory, operation: str, limit: int, call, *, size: int = PAGE_SIZE, **params) -> list[Any]:
    pagination, rows = KomsaPagination(), []
    for page_no in range(1, MAX_PAGES + 1):
        await reserve_call(factory, operation, limit)
        rows += await call(page_no=page_no, num_of_rows=size, pagination=pagination, **params)
        if pagination.complete:
            return rows
    raise ValueError("KOMSA 쪽이 너무 많습니다.")


async def route_stops(factory, client: DataGoKrMaritimeClient, limit: int, report: dict[str, Any]) -> list[dict[str, Any]]:
    """운항항로마다 기항지 순서와 방향별 정차 여부. 원천에는 똑같은 줄이 겹쳐 온다. 기항지가 하나뿐이면 항로가 아니라 뺀다."""
    routes: dict[str, dict[str, Any]] = {}
    for row in await _pages(factory, "komsa/oprt-line-info-v2", limit, client.get_ferry_route_stops, size=STOPS_PAGE_SIZE):
        # 운항항로 코드는 면허항로 안에서만 구분되고 임시 항로에는 없다. 그때는 이름으로 가른다.
        key = f"{row.licensed_route_code}:{row.operating_route_code or row.operating_route_name}"
        route = routes.setdefault(key, dict(
            provider_id=key, source="15157337", name=row.operating_route_name, operating_route_code=row.operating_route_code,
            licensed_route_code=row.licensed_route_code, licensed_route_name=row.licensed_route_name, stops=[]))
        stop = dict(order=row.stop_order, port_code=row.port_code, port_name=row.port_name,
                    stops_forward=row.stops_forward, stops_reverse=row.stops_reverse)
        if stop not in route["stops"]:
            route["stops"].append(stop)
    for route in routes.values():
        route["stops"].sort(key=lambda stop: stop["order"])
    kept = [route for route in routes.values() if len({stop["port_code"] for stop in route["stops"]}) > 1]
    report["single_stop_routes"] = len(routes) - len(kept)
    return kept


def past_months(day: date) -> list[str]:
    """지난달부터 거꾸로 찾아볼 달."""
    last = day.year * 12 + day.month - 2
    return [f"{index // 12}{index % 12 + 1:02d}" for index in range(last, last - LOOKBACK_MONTHS, -1)]


def operated_ratio(planned: int | None, operated: int | None) -> float | None:
    """계획한 편에 견준 운항한 편의 비율. 계획이 없으면 알 수 없다."""
    return round(operated / planned, 4) if planned and operated is not None else None


async def _months(factory, scope: str, api: str, operation: str, limit: int, call, months: list[str], read) -> tuple[list[dict[str, Any]], list[str]]:
    """한쪽 통계의 최근 열두 달과 원천에 자료가 없던 달. `read`는 행에서 코드와 달을 꺼낸다."""
    items, empty, held = [], [], 0
    for month in months:
        if held == MONTHS:
            break
        rows = await _pages(factory, operation, limit, call, month=month)
        if not rows:
            empty.append(month)
            continue
        held += 1
        # 2025-08과 2025-09의 항구 통계는 계획보다 운항이 적은데도 기상 취소가 모든 줄에서 0이다. 세지 않은 값이라 비운다.
        uncounted = not any(row.weather_cancellations for row in rows)
        for row in rows:
            code, found = read(row)
            if found != month:
                raise ValueError("묻지 않은 달의 운항통계입니다.")
            # 2026년 승객 수는 원천이 거의 0으로 채워 내보내지 않는다.
            items.append(dict(
                provider_id=f"{scope}:{code}:{month}", source=api, scope=scope, code=code, month=month,
                planned_sailings=row.planned_sailings, operated_sailings=row.operated_sailings,
                operated_ratio=operated_ratio(row.planned_sailings, row.operated_sailings),
                weather_cancellations=None if uncounted else row.weather_cancellations))
    if len({item["provider_id"] for item in items}) != len(items):
        raise ValueError("같은 코드와 달이 두 번 있습니다.")
    return items, empty


async def monthly(factory, client: DataGoKrMaritimeClient, at: datetime, limit: int, report: dict[str, Any]) -> list[dict[str, Any]]:
    """출발기항지와 면허항로의 월별 계획과 운항. 원천은 몇 달씩 늦거나 비어 있어 자료가 있는 달을 거꾸로 찾는다.

    활용 신청이 둘로 나뉘어 있어 한쪽만 열려도 그쪽은 저장한다. 받아 오던 쪽이 거절되거나 통째로 비면 그쪽은 저장된 행을 이어 쓴다.
    거절은 `report["problem"]`으로 남겨 저장한 뒤 실패로 알린다. 행의 `collected_at`은 실제로 받은 시각이라 이어 쓴 행은 옛 시각을 지킨다.
    """
    before: dict[str, list[dict[str, Any]]] = {}
    async with factory() as session:
        for row, stored in await saved(session, MONTHLY):
            before.setdefault(row["scope"], []).append({"collected_at": stored.isoformat(), **row})
    months, items, received, refused = past_months(at.astimezone(SEOUL_TZ).date()), [], False, None
    for scope, api, operation, call, read in (
        ("port", "15142310", "komsa/monthly-dpt-pt-stts", client.get_ferry_port_monthly_statistics,
         lambda row: (row.departure_port_code, row.departure_month)),
        ("route", "15142313", "komsa/monthly-route-pt-oprt-stts", client.get_ferry_route_monthly_statistics,
         lambda row: (row.route_code, row.month)),
    ):
        try:
            found, empty = await _months(factory, scope, api, operation, limit, call, months, read)
        except KricAuthError as error:
            refused = error
            if scope in before:
                items += before[scope]
                report[f"{scope}_statistics"] = "거절되어 직전 자료를 둠"
                report["problem"] = "받아 오던 운항통계가 거절됐습니다."
            else:
                report[f"{scope}_statistics"] = "신청 필요"
            continue
        received = received or bool(found)
        if not found and scope in before:
            items += before[scope]
            report[f"{scope}_statistics"] = "원천이 비어 직전 자료를 둠"
            continue
        items += [{**item, "collected_at": at.isoformat()} for item in found]
        report[f"{scope}_latest_month"] = max((item["month"] for item in found), default="없음")
        if empty:
            report[f"{scope}_months_not_in_source"] = ", ".join(empty)
    if not received:
        raise refused or ValueError("운항통계가 모두 비었습니다.")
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
