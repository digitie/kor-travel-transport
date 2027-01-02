"""공항버스, 국립공원 주차장, 주차장의 남은 자리. 실응답이 아니라 명세로 만든 값이다."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from datagokr import DataGoKrClient
from datagokr.exceptions import ApiErrorResponse, ResponseParseError, TransportError
from knps.exceptions import KnpsAuthError
from kric import KricAuthError
from krairport import AirportBusLine, PaginatedResult
from krairport.exceptions import KrairportAuthError, KrairportServerError
from sqlalchemy import select

from app.core.time_utils import now_utc
from app.mobility import SPACES_STALE_AFTER, publish
from app.models import MobilityRecord, ProviderDailyCalls
from app.services import supplement_collection as supplement
from app.services.mobility_collection import SavedWithProblem
from app.services.mobility_progress import DailyLimitReached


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


async def test_bus_lines_out_of_service_and_empty_fares():
    """2027-01-02 김포공항 응답에서 본 모양이다. 경로 칸의 중단은 노선 전체의 중단이 아니다."""
    class Lines:
        async def airport_bus_lines(self, *, airport_code, page_no, num_of_rows):
            rows = [] if airport_code != "GMP" else [
                _line("GMP", "강릉", cash_fare=27200, interval_description="*코로나19로 인한 노선 운행중지*"),
                _line("GMP", "원주행", interval_description="* 코로나19로 인하여 3/17(화)부터 운행중단 *\n\n*원주터미널 033)734-4114"),
                _line("GMP", "50", cash_fare=0, card_fare=0, interval_description="약 6 ~ 7분 간격 운행"),
                _line("GMP", "6101", route_description="`20.3.30(월)부터 국제선 운행중단\n김포공항 국내선 - 노원역")]
            return PaginatedResult(total=len(rows), page=1, size=num_of_rows, items=rows)

    east, wonju, city, nowon = await supplement.airport_buses(Lines())
    for line in (east, wonju):
        assert line["suspended"] is True and not any(line[name] for name in ("cash_fare", "card_fare", "first_time", "last_time"))
    assert "운행중지" in east["interval"]
    assert (city["suspended"], city["cash_fare"], city["card_fare"], city["first_time"]) == (False, None, None, "07:20")
    assert (nowon["suspended"], nowon["cash_fare"]) == (False, 3000)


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
    assert datetime.fromisoformat(items[0]["availability_collected_at"]) >= at
    assert report == {"complete": True, "pages": 1, "failed_pages": 0, "updated": 3, "kept": 0, "unmatched": 2, "with_spaces": 1}


def _pages(monkeypatch, pages, total=None, busy=None):
    """쪽 번호마다 다른 답. None은 2027-01-02에 본 실패 모양(HTTP 200이지만 JSON이 아니다)이고 숫자는 HTTP 상태다."""
    calls = []
    total = total or (len(pages) - 1) * 100 + len(pages[-1])

    async def handle(self, request):
        number = int(request.url.params["pageNo"])
        calls.append(number)
        if busy is not None:
            busy.append(busy[-1] + 1)
            await asyncio.sleep(0)
            busy.append(busy[-1] - 1)
        rows = pages[number - 1]
        if isinstance(rows, int):
            return httpx.Response(rows, request=request)
        if rows is None:
            return httpx.Response(200, text="{ result_desc:'fail', result_code:'-999', http_status:'200' }", request=request)
        return httpx.Response(200, request=request, json={
            "resultCode": "0", "resultMsg": "SUCCESS", "pageNo": str(number), "numOfRows": "100", "totalCount": str(total), "PrkRealtimeInfo": rows})
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return calls


def _hundred(page, available="5"):
    return [_spaces_row(f"{page}-{n}", available) for n in range(100)]


@pytest.fixture
def fast(monkeypatch):
    """초당 한 번의 간격을 기다리지 않는다."""
    client = DataGoKrClient
    monkeypatch.setattr("datagokr.DataGoKrClient", lambda **options: client(**{**options, "max_rps": 1000}))


async def _spaces(factory, report):
    from app.services.mobility_collection import collect

    await collect(factory, "parking-spaces", "fixture", report=report)
    return await _saved_spaces(factory)


async def _saved_spaces(factory):
    async with factory() as session:
        return {row["provider_id"]: row for row in await session.scalars(
            select(MobilityRecord.payload).where(MobilityRecord.dataset == "parking-spaces"))}


async def test_a_failed_page_keeps_only_its_own_old_spaces(client, monkeypatch, fast):
    factory, report = client.app.state.session_factory, {}
    _pages(monkeypatch, [_hundred(1), _hundred(2), _hundred(3)[:40]])
    first = await _spaces(factory, report)
    assert len(first) == 240 and report["complete"] and report["kept"] == 0
    report = {}
    _pages(monkeypatch, [_hundred(1, "9"), None, _hundred(3, "9")[:40]])
    with pytest.raises(SavedWithProblem, match="20%"):  # 세 쪽 가운데 하나라 기준을 넘는다.
        await _spaces(factory, report)
    second = await _saved_spaces(factory)
    assert (report["complete"], report["failed_pages"], report["updated"], report["kept"]) == (False, 1, 140, 100)
    assert second["1-0"]["available_spaces"] == second["3-0"]["available_spaces"] == 9
    assert second["2-0"] == first["2-0"]  # 값도 받은 시각도 그대로라 시간이 지나면 오래됨으로 표시된다.
    # 모두 받으면 원천에서 사라진 곳을 지운다.
    _pages(monkeypatch, [_hundred(1)[:30]])
    assert len(await _spaces(factory, {})) == 30


async def test_rows_that_moved_between_pages(client, monkeypatch, fast):
    """받는 사이에 줄이 밀리면 같은 곳이 두 번 온다. 번호만 같고 다른 곳이면 버린다."""
    moved, other = _spaces_row("1-0", "7"), {**_spaces_row("1-1", "7"), "prk_plce_nm": "다른 곳"}
    _pages(monkeypatch, [_hundred(1), [moved, other]])
    saved = await _spaces(client.app.state.session_factory, {})
    assert saved["1-0"]["available_spaces"] in (5, 7) and "1-1" not in saved and len(saved) == 99


async def test_spaces_stop_asking_when_the_source_is_down(client, monkeypatch, fast):
    factory, busy, report = client.app.state.session_factory, [0], {}
    # 시작하는 쪽은 시각마다 다르다. 첫 쪽 말고는 모두 실패하게 해 어느 시각에 돌려도 같은 결과가 나오게 한다.
    calls = _pages(monkeypatch, [_hundred(1), *[None] * 31], total=3200, busy=busy)
    # 받은 쪽은 저장하되 실패로 끝내 운영자가 알게 한다.
    with pytest.raises(SavedWithProblem, match="20%"):
        await _spaces(factory, report)
    async with factory() as session:
        assert len(list(await session.scalars(select(MobilityRecord.ordinal).where(MobilityRecord.dataset == "parking-spaces")))) == 100
    assert len(calls) <= 1 + supplement.SPACES_MAX_FAILURES_IN_A_ROW + supplement.SPACES_CONCURRENCY and max(busy) <= 2
    assert report["failed_pages"] == 31 and report["pages"] == 32
    _pages(monkeypatch, [_hundred(1), 403, _hundred(3)])
    with pytest.raises(TransportError):
        await _spaces(factory, {})


async def test_spaces_count_calls_and_stop_at_the_daily_limit(client, monkeypatch, fast):
    factory = client.app.state.session_factory
    monkeypatch.setattr(supplement, "SPACES_DAILY_CALLS", 3)
    calls, report = _pages(monkeypatch, [_hundred(1), _hundred(2), _hundred(3), _hundred(4), _hundred(5)[:1]]), {}
    with pytest.raises(SavedWithProblem):
        await _spaces(factory, report)
    assert len(await _saved_spaces(factory)) >= 201 and len(calls) == 3 and report["failed_pages"] == 2
    async with factory() as session:
        assert await session.scalar(select(ProviderDailyCalls.calls).where(ProviderDailyCalls.operation == "15099883")) == 3
    with pytest.raises(DailyLimitReached):
        await _spaces(factory, {})


async def test_spaces_start_no_page_after_the_time_for_one_run(client, monkeypatch, fast):
    monkeypatch.setattr(supplement, "SPACES_RUN_SECONDS", -1)
    calls = _pages(monkeypatch, [_hundred(1), _hundred(2)[:50]])
    with pytest.raises(SavedWithProblem):
        await _spaces(client.app.state.session_factory, {})
    assert len(await _saved_spaces(client.app.state.session_factory)) == 100 and calls == [1]


async def test_one_missing_page_in_five_is_still_a_success(client, monkeypatch, fast):
    factory, report = client.app.state.session_factory, {}
    _pages(monkeypatch, [_hundred(1), _hundred(2), None, _hundred(4), _hundred(5)])
    assert len(await _spaces(factory, report)) == 400 and report["failed_pages"] == 1 and "problem" not in report


async def test_each_run_starts_at_another_page(client, monkeypatch, fast):
    """늘 중간에 멈추는 날에도 모든 쪽이 차례로 먼저 불린다."""
    clock, second = [now_utc()], set()
    monkeypatch.setattr(supplement, "now_utc", lambda: clock[0])
    monkeypatch.setattr(supplement, "SPACES_CONCURRENCY", 1)

    class Api:
        async def realtime(self, *, page_no, num_of_rows):
            calls.append(page_no)
            return SimpleNamespace(items=[], total_count=1000, total_pages=10)

    async def free(*_args):
        return 1

    monkeypatch.setattr(supplement, "reserve_call", free)
    for hour in range(17):
        calls = []
        clock[0] += timedelta(hours=1)
        _, missing, whole = await supplement._space_pages(None, SimpleNamespace(parking_info=Api()))
        assert sorted(calls) == list(range(1, 11)) and calls[0] == 1 and not missing and whole
        second.add(calls[1])
    assert second == set(range(2, 11))


async def test_the_same_lot_twice_at_one_time_with_other_values_is_dropped(client, monkeypatch, fast):
    _pages(monkeypatch, [[_spaces_row("A", "12"), _spaces_row("A", "30"), _spaces_row("B", "7"), _spaces_row("B", "7"), _spaces_row("C", "1")]])
    saved = await _spaces(client.app.state.session_factory, {})
    assert {number: row["available_spaces"] for number, row in saved.items()} == {"B": 7, "C": 1}


def test_spaces_stay_valid_until_the_next_run_is_saved():
    # 회차가 가장 길 때도 첫 쪽의 값이 다음 저장까지 남는다.
    assert timedelta(hours=1, seconds=supplement.SPACES_RUN_SECONDS + supplement.SPACES_PAGE_SECONDS) < SPACES_STALE_AFTER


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
    async def save(received):
        async with client.app.state.session_factory.begin() as session:
            await publish(session, "parking-spaces", [
                {"provider_id": "A", "available_spaces": 1, "availability_collected_at": received.isoformat()}], now_utc())

    path = "/v1/transport/mobility/parking-spaces"
    asyncio.run(save(now_utc() - SPACES_STALE_AFTER - timedelta(seconds=1)))
    old = client.get(path).json()["items"][0]
    assert old["is_stale"] is True and old["available_spaces"] is None
    asyncio.run(save(now_utc()))
    new = client.get(path).json()["items"][0]
    assert new["is_stale"] is False and new["available_spaces"] == 1


@pytest.mark.parametrize(("error", "expected"), [
    (KrairportAuthError("x"), True), (KnpsAuthError("x", provider="p", endpoint="e"), True),
    (TransportError("x", 403), True), (ApiErrorResponse("30", "x"), True),
    (KrairportServerError("x"), False), (TransportError("x", 500), False), (ApiErrorResponse("22", "x"), False),
])
async def test_only_missing_permission_becomes_application_required(client, monkeypatch, error, expected):
    async def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(supplement, "parking_spaces", fail)
    factory = client.app.state.session_factory
    with pytest.raises(supplement.ApplicationRequired if expected else type(error)):
        await supplement.collect(factory, "parking-spaces", "fixture", now_utc(), {})
    # 받아 오던 자료가 거절되면 신청 전이 아니라 실패다.
    async with factory.begin() as session:
        await publish(session, "parking-spaces", [{"provider_id": "A"}], now_utc())
    with pytest.raises(type(error)):
        await supplement.collect(factory, "parking-spaces", "fixture", now_utc(), {})


@pytest.mark.parametrize("dataset", ["small-ferry", "ferry-license", "ferry-facility", "ferry-booking"])
async def test_public_files_never_wait_for_an_application(client, monkeypatch, dataset):
    async def refuse(*_args):
        raise KricAuthError("HTTP 403")

    monkeypatch.setattr(supplement, "_ferry", refuse)
    with pytest.raises(KricAuthError):
        await supplement.collect(client.app.state.session_factory, dataset, "fixture", now_utc(), {})


def test_sdk_reads_the_realtime_operation():
    assert callable(DataGoKrClient(api_key="fixture").parking_info.realtime)
