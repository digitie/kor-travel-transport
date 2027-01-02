"""공항버스, 국립공원 주차장, 주차장의 남은 자리. 실응답이 아니라 명세로 만든 값이다."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from datagokr import DataGoKrClient
from datagokr.exceptions import ApiErrorResponse, ResponseParseError, TransportError
from knps.exceptions import KnpsAuthError
from krairport import AirportBusLine, PaginatedResult
from krairport.exceptions import KrairportAuthError, KrairportServerError
from sqlalchemy import select

from app.core.time_utils import now_utc
from app.mobility import SPACES_STALE_AFTER, publish
from app.models import MobilityRecord
from app.services import supplement_collection as supplement


def _line(code, number, **values):
    return AirportBusLine(**{**dict(
        airport_code=code, route_name=str(number), category="급행", boarding_location="1번 정류장", route_description="공항-시청",
        cash_fare=3000, card_fare=None, first_time="07:20", last_time="21:30", interval_description="35~70분", contact=None), **values})


class Buses:
    def __init__(self, totals, short=False):
        self.totals, self.short, self.calls = totals, short, []

    async def airport_bus_lines(self, *, airport_code, page_no, num_of_rows):
        self.calls.append((airport_code, page_no))
        total = self.totals.get(airport_code, 0)
        numbers = range((page_no - 1) * num_of_rows, min(total, page_no * num_of_rows))
        return PaginatedResult(total=total, page=page_no, size=num_of_rows,
                               items=[] if self.short and page_no == 2 else [_line(airport_code, n) for n in numbers])


async def test_bus_lines_are_read_for_every_airport_and_page():
    source = Buses({"CJU": 222, "GMP": 1})
    items = await supplement.airport_buses(source)
    assert len(items) == 223 and {item["airport_code"] for item in items} == {"CJU", "GMP"}
    assert [page for code, page in source.calls if code == "CJU"] == [1, 2, 3]
    assert ("PUS", 1) in source.calls and not [code for code, _ in source.calls if code == "ICN"]
    with pytest.raises(ValueError, match="맞지 않습니다"):
        await supplement.airport_buses(Buses({"CJU": 222}, short=True))


def test_bus_api_per_airport(client):
    path = "/v1/transport/airports/{}/buses"
    assert client.get(path.format("CJU")).json()["code"] == "EXPORT_NO_HISTORY"

    async def save():
        async with client.app.state.session_factory.begin() as session:
            await publish(session, "airport-bus", await supplement.airport_buses(Buses({"CJU": 2, "GMP": 1})), now_utc())

    asyncio.run(save())
    body = client.get(path.format("cju")).json()
    assert body["provider"] == "한국공항공사" and [item["name"] for item in body["items"]] == ["0", "1"]
    assert body["items"][0]["interval"] == "35~70분"
    assert client.get(path.format("PUS")).json()["code"] == "AIRPORT_BUS_NOT_FOUND"


def _park_client(*rows):
    async def read_rows(key):
        assert key == "parking_lots"
        return rows
    return SimpleNamespace(openapi=SimpleNamespace(read_rows=read_rows))


async def test_park_lots_join_only_on_name_and_address(monkeypatch):
    from app.mobility import match_key

    async def lots(_factory):
        return {match_key("성삼재 주차장", "구례군 1"): 7, match_key("겹친 주차장", "구례군 2"): None}

    monkeypatch.setattr(supplement, "_public_lots", lots)
    row = {"recordId": "P1", "parkingName": "성삼재 주차장", "address": "구례군 1", "parkName": "지리산", "asOf": "2025-12-31",
           "totalSpaces": "1,000", "largeSpaces": 0}
    report = {}
    items = await supplement.park_parking(None, _park_client(
        row, {**row, "recordId": "P2", "address": "남원시 1"}, {**row, "recordId": "P3", "parkingName": "겹친 주차장", "address": "구례군 2"},
    ), report)
    assert [item["public_parking_id"] for item in items] == [7, None, None] and report == {"unmatched": 2}
    assert (items[0]["capacity"], items[0]["large_spaces"], items[0]["reference_date"]) == (1000, 0, "2025-12-31")
    with pytest.raises(ValueError):
        await supplement.park_parking(None, _park_client(row, row), {})


def _spaces_body(rows, total=None):
    return httpx.Response(200, json={"resultCode": "0", "resultMsg": "SUCCESS", "pageNo": "1", "numOfRows": "100",
                                     "totalCount": str(total or len(rows)), "PrkRealtimeInfo": rows})


def _spaces_row(number, available, total="49"):
    return {"prk_center_id": number, "prk_plce_nm": "사강", "prk_plce_adres": "화성시 1", "pkfc_ParkingLots_total": total,
            "pkfc_Available_ParkingLots_total": available}


def _answer(monkeypatch, response):
    async def handle(self, request):
        return httpx.Response(response.status_code, content=response.content, request=request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)


async def test_spaces_use_the_received_time_and_never_trust_zero(client, monkeypatch):
    factory, at = client.app.state.session_factory, now_utc()
    async with factory.begin() as session:
        await publish(session, "parking-live", [{"provider_id": "A", "name": "사강", "address": "화성시 1"}], at)
    _answer(monkeypatch, _spaces_body([_spaces_row("A", "12"), _spaces_row("B", "0"), _spaces_row("C", "50")]))
    report = {}
    items = await supplement.collect(factory, "parking-spaces", "fixture", at, report)
    assert [(item["reported_spaces"], item["available_spaces"]) for item in items] == [(12, 12), (0, None), (50, None)]
    assert all(item["observed_at"] is None and item["time_basis"] == "received" for item in items)
    assert items[0]["availability_collected_at"] == at.isoformat()
    assert report == {"unmatched": 2, "with_spaces": 1}


async def test_a_failed_body_with_http_200_keeps_the_last_spaces(client, monkeypatch):
    from app.services.mobility_collection import collect

    factory = client.app.state.session_factory
    _answer(monkeypatch, _spaces_body([_spaces_row("A", "12")]))
    assert await collect(factory, "parking-spaces", "fixture") == 1
    # 2027-01-02에 본 실패 모양. HTTP 200이지만 JSON이 아니다.
    _answer(monkeypatch, httpx.Response(200, text="{ result_desc:'fail', result_code:'-999', http_status:'200' }"))
    with pytest.raises(ResponseParseError):
        await collect(factory, "parking-spaces", "fixture")
    async with factory() as session:
        (row,) = await session.scalars(select(MobilityRecord).where(MobilityRecord.dataset == "parking-spaces"))
    assert row.payload["available_spaces"] == 12


def test_old_spaces_are_marked_stale(client):
    async def save(at):
        async with client.app.state.session_factory.begin() as session:
            await publish(session, "parking-spaces", [{"provider_id": "A", "available_spaces": 1}], at)

    path = "/v1/transport/mobility/parking-spaces"
    asyncio.run(save(now_utc() - SPACES_STALE_AFTER - timedelta(seconds=1)))
    assert client.get(path).json()["items"][0]["is_stale"] is True
    asyncio.run(save(now_utc()))
    assert client.get(path).json()["items"][0]["is_stale"] is False


@pytest.mark.parametrize(("error", "expected"), [
    (KrairportAuthError("x"), True), (KnpsAuthError("x", provider="p", endpoint="e"), True),
    (TransportError("x", 403), True), (ApiErrorResponse("30", "x"), True),
    (KrairportServerError("x"), False), (TransportError("x", 500), False), (ApiErrorResponse("22", "x"), False),
])
async def test_only_missing_permission_becomes_application_required(monkeypatch, error, expected):
    async def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(supplement, "parking_spaces", fail)
    with pytest.raises(supplement.ApplicationRequired if expected else type(error)):
        await supplement.collect(None, "parking-spaces", "fixture", now_utc(), {})


def test_sdk_reads_the_realtime_operation():
    assert callable(DataGoKrClient(api_key="fixture").parking_info.realtime)
