"""공항버스, 국립공원 주차장, 주차장의 남은 자리, 배편 보강 자료(`ferry_supplement_collection`). `mobility_collection.collect`가 부르고 전체를 한 번에 바꾼다.

어느 한 쪽이라도 실패하면 게시하지 않는다. 공개 자료는 직전 완성본 그대로다.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.mobility import match_key
from app.models import MobilityRecord, PublicParkingLot
from app.services import ferry_supplement_collection as ferry

DATASETS = ("airport-bus", "park-parking", "parking-spaces", *ferry.DATASETS)
BUS_PAGE_SIZE = 100
BUS_MAX_PAGES = 20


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
                values = dict(
                    airport_code=code, airport_name=get_airport(code).name_korean, name=line.route_name,
                    category=line.category, boarding_location=line.boarding_location, route=line.route_description,
                    cash_fare=line.cash_fare, card_fare=line.card_fare, first_time=line.first_time,
                    last_time=line.last_time, interval=line.interval_description, contact=line.contact)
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


async def parking_spaces(factory, client, at: datetime, report: dict[str, Any]) -> list[dict[str, Any]]:
    """주차장의 남은 자리. 원천이 기준 시각을 주지 않아 받기 시작한 시각을 쓴다."""
    from app.services.mobility_collection import parking_index

    async with factory() as session:
        known = set(await session.scalars(select(MobilityRecord.payload["provider_id"].as_string()).where(
            MobilityRecord.dataset == "parking-live")))
    items = []
    for identifier, row in (await parking_index(client.parking_info.realtime)).items():
        if row is None:
            continue  # 같은 번호가 둘이면 어느 주차장인지 알 수 없다.
        total, reported = _count(row.get("pkfc_ParkingLots_total")), _count(row.get("pkfc_Available_ParkingLots_total"))
        # 0이 만차인지 값을 보내지 않은 것인지 원천이 구분하지 않는다. 전체보다 많은 값도 믿지 않는다.
        usable = bool(reported) and (not total or reported <= total)
        items.append(dict(
            provider_id=identifier, source="15099883", name=_text(row.get("prk_plce_nm")),
            address=_text(row.get("prk_plce_adres")), capacity=total, reported_spaces=reported,
            available_spaces=reported if usable else None,
            observed_at=None, availability_collected_at=at.isoformat(), time_basis="received"))
    report["unmatched"] = sum(item["provider_id"] not in known for item in items)
    report["with_spaces"] = sum(item["available_spaces"] is not None for item in items)
    return items


def _needs_application(error: Exception) -> bool:
    from datagokr.exceptions import ApiErrorResponse, TransportError
    from knps.exceptions import KnpsAuthError
    from kric import KricAuthError
    from krairport import KrairportAuthError

    return (isinstance(error, (KnpsAuthError, KrairportAuthError, KricAuthError))
            or isinstance(error, TransportError) and error.status_code in (401, 403)
            or isinstance(error, ApiErrorResponse) and error.code in ("20", "30"))


async def _ferry(factory, dataset: str, key: str, at: datetime, report: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    from kric import DataGoKrMaritimeClient, FerryFileClient

    if dataset in (ferry.STOPS, ferry.MONTHLY):
        async with DataGoKrMaritimeClient(key) as client:
            if dataset == ferry.STOPS:
                return await ferry.route_stops(factory, client, limit)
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
            return await parking_spaces(factory, client, at, report)
    except Exception as error:
        if _needs_application(error):
            raise ApplicationRequired(dataset) from None
        raise
