"""공항버스, 국립공원 주차장, 주차장의 남은 자리, 배편 보강 자료(`ferry_supplement_collection`). `mobility_collection.collect`가 부르고 전체를 한 번에 바꾼다.

어느 한 쪽이라도 실패하면 게시하지 않고 직전 완성본을 그대로 둔다. 주차장의 남은 자리만 예외로, 받은 주차장만 고친다.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.core.time_utils import now_utc
from app.mobility import match_key
from app.models import MobilityRecord, PublicParkingLot
from app.services import ferry_supplement_collection as ferry
from app.services.mobility_progress import DailyLimitReached, reserve_call

logger = logging.getLogger(__name__)

DATASETS = ("airport-bus", "park-parking", "parking-spaces", *ferry.DATASETS)
BUS_PAGE_SIZE = 100
BUS_MAX_PAGES = 20
#: 간격 칸에 적힌 중단 안내. 2027-01-02에 김포공항 노선 열네 개에 있었다.
SUSPENDED = re.compile(r"운행\s*(?:중지|중단)")
#: 주차장의 남은 자리. 2027-01-02에 100줄은 20초쯤 걸렸고 더 크게는 받지 못했다. 전체는 쉰 쪽쯤이다.
SPACES_PAGE_SIZE = 100
SPACES_PAGE_SECONDS = 60
SPACES_CONCURRENCY = 2
#: 한 회차가 쪽을 새로 부르는 시간. 다음 회차(한 시간 뒤)와 남은 자리를 숨기는 기준(`mobility.SPACES_STALE_AFTER`)보다 짧다.
SPACES_RUN_SECONDS = 25 * 60
#: 앱이 스스로 지키는 하루 호출 수. 정기 회차는 800번쯤이다. SDK가 한 쪽을 세 번까지 다시 불러도 원천 한도 10,000번 안이다.
SPACES_DAILY_CALLS = 1500
#: 한 회차에 이보다 많은 쪽을 받지 못하면 받은 것만 저장하고 실패로 알린다.
SPACES_MAX_MISSING = 0.2
#: 이만큼 이어서 실패하면 원천이 멈췄거나 한도를 넘은 것으로 보고 더 부르지 않는다.
SPACES_MAX_FAILURES_IN_A_ROW = 5


class ApplicationRequired(RuntimeError):
    """공공데이터포털 활용 신청이 끝나지 않았다. 실패로 쌓지 않고 "신청 필요"로 남긴다."""


def _text(value: Any) -> str | None:
    return str(value).strip() or None if value is not None else None


def _count(value: Any) -> int | None:
    found = (_text(value) or "").replace(",", "").removesuffix(".0")
    return int(found) if found.isascii() and found.isdigit() else None


async def airport_buses(client) -> list[dict[str, Any]]:
    """한국공항공사 공항마다 노선을 모두 받는다. 응답에 공항 코드가 없어 공항마다 부른다."""
    from krairport import KAC_AIRPORTS, get_airport

    items: list[dict[str, Any]] = []
    for code in sorted(KAC_AIRPORTS):
        received, total = 0, None
        for page_no in range(1, BUS_MAX_PAGES + 1):
            page = await client.airport_bus_lines(airport_code=code, page_no=page_no, num_of_rows=BUS_PAGE_SIZE)
            total = page.total if total is None else total
            received += len(page)
            if page.total != total or received > total or (not len(page) and received < total):
                raise ValueError("공항버스 쪽과 전체 건수가 맞지 않습니다.")
            for line in page.items:
                if not line.route_name:
                    raise ValueError("노선명이 없는 공항버스입니다.")
                # 경로 칸의 "국제선 운행중단" 같은 글은 노선 전체의 중단이 아니라서 간격 칸만 본다.
                suspended = bool(SUSPENDED.search(line.interval_description or ""))
                values = dict(
                    airport_code=code, airport_name=get_airport(code).name_korean, name=line.route_name,
                    category=line.category, boarding_location=line.boarding_location, route=line.route_description,
                    suspended=suspended, **{name: None if suspended else getattr(line, name) or None
                                            for name in ("cash_fare", "card_fare", "first_time", "last_time")},
                    interval=line.interval_description, contact=line.contact)
                # 원천에 노선 번호 밖의 ID가 없다. 같은 번호가 타는 곳과 경로마다 따로 있어 셋으로 가른다.
                key = "\n".join((code, line.route_name, line.boarding_location or "", line.route_description or ""))
                items.append({"provider_id": hashlib.sha256(key.encode()).hexdigest()[:24], **values,
                              "source": "15158690"})
            if received == total:
                break
        else:
            raise ValueError("공항버스 쪽이 너무 많습니다.")
    return items


async def _public_lots(factory) -> dict[str, int | None]:
    """이름과 주소가 모두 같은 공영주차장. 둘 이상이면 어느 것인지 알 수 없어 None이다."""
    from app.public_parking_routes import current_parking_conditions

    found: dict[str, int | None] = {}
    async with factory() as session:
        for row in await session.execute(select(
            PublicParkingLot.id, PublicParkingLot.name, PublicParkingLot.road_address, PublicParkingLot.land_address,
        ).where(*current_parking_conditions())):
            for key in {match_key(row.name, row.road_address), match_key(row.name, row.land_address)} - {None}:
                found[key] = row.id if found.get(key, row.id) == row.id else None
    return found


async def park_parking(factory, client, report: dict[str, Any]) -> list[dict[str, Any]]:
    """국립공원 주차장. 이름과 주소가 모두 같은 공영주차장에만 잇는다."""
    rows = await client.openapi.read_rows("parking_lots")
    lots = await _public_lots(factory)
    items, seen = [], set()
    for row in rows:
        identifier, name, address = _text(row.get("recordId")), _text(row.get("parkingName")), _text(row.get("address"))
        if not identifier or not name or identifier in seen:
            raise ValueError("국립공원 주차장의 번호나 이름이 없거나 겹칩니다.")
        seen.add(identifier)
        key = match_key(name, address)
        items.append(dict(
            provider_id=identifier, source="15179670", name=name, address=address,
            park_id=_text(row.get("parkId")), park_name=_text(row.get("parkName")), office=_text(row.get("office")),
            capacity=_count(row.get("totalSpaces")), large_spaces=_count(row.get("largeSpaces")),
            small_spaces=_count(row.get("smallSpaces")), area_m2=_text(row.get("areaM2")),
            reference_date=_text(row.get("asOf")), public_parking_id=lots.get(key) if key else None))
    report["unmatched"] = sum(item["public_parking_id"] is None for item in items)
    return items


async def _space_pages(factory, client) -> tuple[list[tuple[datetime, list[dict[str, Any]]]], int, bool]:
    """받은 쪽(받은 시각과 행), 받지 못한 쪽의 수, 목록 전체를 빠짐없이 받았는가.

    원천이 100줄에 20초쯤 걸려 둘씩 나눠 받는다. 첫 쪽을 받지 못하면 전체 쪽수를 모르므로 실패다.
    """
    async def read(page_no: int):
        await reserve_call(factory, "15099883", SPACES_DAILY_CALLS)
        async with asyncio.timeout(SPACES_PAGE_SECONDS):
            page = await client.parking_info.realtime(page_no=page_no, num_of_rows=SPACES_PAGE_SIZE)
        return now_utc(), page

    clock = asyncio.get_running_loop().time
    until = clock() + SPACES_RUN_SECONDS
    at, first = await read(1)
    received, in_a_row = {1: (at, first)}, 0
    denied: Exception | None = None
    rest = list(range(2, first.total_pages + 1))
    # 중간에 멈춰도 늘 같은 뒤쪽 주차장이 빠지지 않게 회차마다 시작 쪽을 옮긴다. 황금비라 쪽수와 관계없이 고르게 흩어진다.
    start = int(at.timestamp() // 3600 * 0.618034 % 1 * len(rest))
    waiting = iter(rest[start:] + rest[:start])

    async def work() -> None:
        nonlocal denied, in_a_row
        for page_no in waiting:
            if denied or in_a_row >= SPACES_MAX_FAILURES_IN_A_ROW or clock() > until:
                return
            try:
                received[page_no] = await read(page_no)
                in_a_row = 0
            except DailyLimitReached:
                logger.warning("parking-spaces stopped at page=%d: daily call limit", page_no)
                return
            except Exception as error:  # noqa: BLE001 - 한 쪽의 실패로 나머지를 버리지 않는다. 원문에 주소와 키가 있을 수 있어 종류만 남긴다.
                if _needs_application(error):
                    denied = error
                in_a_row += 1
                logger.warning("parking-spaces page=%d failed error=%s", page_no, type(error).__name__)

    async with asyncio.TaskGroup() as group:
        for _ in range(SPACES_CONCURRENCY):
            group.create_task(work())
    if denied:
        raise denied
    pages = [received[page_no] for page_no in sorted(received)]
    # 받는 사이에 전체 수가 바뀌면 줄이 밀려 빠진 곳이 있을 수 있다.
    whole = len(received) == first.total_pages and {page.total_count for _, page in pages} == {first.total_count}
    return [(at, [item.raw for item in page.items]) for at, page in pages], first.total_pages - len(received), whole


async def parking_spaces(factory, client, report: dict[str, Any]) -> list[dict[str, Any]]:
    """주차장의 남은 자리. 원천이 기준 시각을 주지 않아 쪽을 받은 시각을 쓴다.

    받지 못한 쪽이 있으면 받은 주차장만 고치고 나머지는 전에 받은 값과 시각을 그대로 둔다.
    """
    pages, missing, whole = await _space_pages(factory, client)
    async with factory() as session:
        known = set(await session.scalars(select(MobilityRecord.payload["provider_id"].as_string()).where(
            MobilityRecord.dataset == "parking-live")))
        before = {} if whole else {row["provider_id"]: row for row in await session.scalars(
            select(MobilityRecord.payload).where(MobilityRecord.dataset == "parking-spaces"))}
    fresh: dict[str, dict[str, Any] | None] = {}
    for at, rows in pages:
        for row in rows:
            identifier = _text(row.get("prk_center_id"))
            if not identifier:
                continue
            total, reported = _count(row.get("pkfc_ParkingLots_total")), _count(row.get("pkfc_Available_ParkingLots_total"))
            # 0이 만차인지 값을 보내지 않은 것인지 원천이 구분하지 않는다. 2027-01-02에는 열에 일곱이 0이었다. 전체보다 많은 값도 믿지 않는다.
            usable = bool(reported) and (not total or reported <= total)
            item = dict(
                provider_id=identifier, source="15099883", name=_text(row.get("prk_plce_nm")),
                address=_text(row.get("prk_plce_adres")), capacity=total, reported_spaces=reported,
                available_spaces=reported if usable else None,
                observed_at=None, availability_collected_at=at.isoformat(), time_basis="received")
            other = fresh.get(identifier, item)
            # 줄이 밀려 같은 주차장이 두 쪽에 나오면 나중 것을 쓴다. 이름이나 주소가 다르거나, 같은 때 받은 값이 다르면 어느 것이 맞는지 알 수 없다.
            same = other is not None and (other["name"], other["address"]) == (item["name"], item["address"]) and (
                other == item or other["availability_collected_at"] != item["availability_collected_at"])
            fresh[identifier] = max(other, item, key=lambda found: found["availability_collected_at"]) if same else None
    items = [item for item in (before | fresh).values() if item is not None]
    updated = [item for item in fresh.values() if item is not None]
    report.update(complete=whole, pages=len(pages) + missing, failed_pages=missing, updated=len(updated), kept=len(items) - len(updated),
                  unmatched=sum(item["provider_id"] not in known for item in items),
                  with_spaces=sum(item["available_spaces"] is not None for item in updated))
    if missing > SPACES_MAX_MISSING * (len(pages) + missing):
        report["problem"] = "주차장의 남은 자리에서 받지 못한 쪽이 20%를 넘었습니다."
    return items


def _needs_application(error: Exception) -> bool:
    from datagokr.exceptions import ApiErrorResponse, TransportError
    from knps.exceptions import KnpsAuthError
    from kric import KricAuthError
    from krairport import KrairportAuthError

    return (isinstance(error, (KnpsAuthError, KrairportAuthError, KricAuthError))
            or isinstance(error, TransportError) and error.status_code in (401, 403)
            or isinstance(error, ApiErrorResponse) and error.code in ("20", "30"))


async def _received_before(factory, dataset: str) -> bool:
    async with factory() as session:
        return await session.scalar(select(MobilityRecord.ordinal).where(MobilityRecord.dataset == dataset).limit(1)) is not None


async def _ferry(factory, dataset: str, key: str, at: datetime, report: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    from kric import DataGoKrMaritimeClient, FerryFileClient

    if dataset in (ferry.STOPS, ferry.MONTHLY):
        async with DataGoKrMaritimeClient(key) as client:
            if dataset == ferry.STOPS:
                return await ferry.route_stops(factory, client, limit, report)
            return await ferry.monthly(factory, client, at, limit, report)
    async with FerryFileClient() as client:
        if dataset == ferry.SMALL:
            return await ferry.small_ferries(client, report)
        read = {ferry.LICENSE: ferry.licenses, ferry.FACILITY: ferry.facilities,
                ferry.BOOKING: ferry.bookings}[dataset]
        return await read(client)


async def collect(
    factory, dataset: str, key: str, at: datetime, report: dict[str, Any], komsa_daily_limit: int = 100,
) -> list[dict[str, Any]]:
    try:
        if dataset in ferry.DATASETS:
            return await _ferry(factory, dataset, key, at, report, komsa_daily_limit)
        if dataset == "airport-bus":
            from krairport import KrairportClient

            async with KrairportClient(key, None, timeout=30, max_rps=2) as client:
                return await airport_buses(client)
        if dataset == "park-parking":
            from knps import KnpsClient

            async with KnpsClient(api_key=key, timeout=30, max_rps=2) as client:
                return await park_parking(factory, client, report)
        from datagokr import DataGoKrClient

        async with DataGoKrClient(api_key=key, timeout=60, max_rps=1) as client:
            return await parking_spaces(factory, client, report)
    except Exception as error:
        # 받아 오던 자료가 거절된 것은 키 만료나 승인 취소라 실패다. 키 없이 받는 파일은 신청할 것이 없다.
        if dataset not in ferry.FILES and _needs_application(error) and not await _received_before(factory, dataset):
            raise ApplicationRequired(dataset) from None
        raise
