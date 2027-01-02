"""공항 출발 상태의 수집, 저장, 조회. 응답 모양은 2027-01-02의 실제 응답과 같다."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest
from krairport import AirportCongestion, AirportProcessTime, DepartureGateWait
from krairport.exceptions import KrairportAuthError, KrairportServerError
from sqlalchemy import select

from app.core.time_utils import SEOUL_TZ, now_utc
from app.models import MobilityRecord, ProviderDailyCalls
from app.services import airport_departure as departure

NOON = datetime(2027, 1, 4, 12, 3, tzinfo=SEOUL_TZ)


class Client:
    """제공기관 대신 답한다. `broken`에 든 자료는 그 오류를 낸다."""

    def __init__(self, broken=None, gates=True, operating=True, clock="12:00", v1=("GMP", "PUS", "TAE", "CJJ", "CJU")):
        self.broken, self.gates, self.operating, self.clock = broken or {}, gates, operating, clock
        self.v1 = v1
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    def _call(self, name):
        self.calls.append(name)
        if name in self.broken:
            raise self.broken[name]

    async def airport_congestion(self, *, operation):
        self._call(f"congestion-{operation}")
        return [AirportCongestion(airport_code=code, process_time=self.clock, section1_level=1, section2_level=3,
                                  section3_level=2, overall_level=2) for code in self._codes(operation)]

    def _codes(self, operation):
        return self.v1 if operation == "v1" else ("GMP", "PUS", "TAE", "CJJ", "CJU")

    async def airport_process_time(self, *, operation):
        self._call(f"process-time-{operation}")
        return [AirportProcessTime(airport_code=code, process_time=self.clock, operating=self.operating, section1_seconds=1260,
                                   section2_seconds=217, section3_seconds=180, section4_seconds=1472, total_seconds=1657)
                for code in self._codes(operation)]

    async def departure_gate_waits(self, *, terminal):
        self._call(f"departure-wait-{terminal.lower()}")
        return [DepartureGateWait(terminal=terminal, gate_id="DG2_E", wait_minutes=60, wait_over_limit=True, queue_length=315,
                                  observed_at=NOON - timedelta(minutes=2), operating_hours="05:00~20:00")] if self.gates else []


def _rows(factory):
    async def read():
        async with factory() as session:
            return {row.payload["provider_id"]: row.payload for row in await session.scalars(
                select(MobilityRecord).where(MobilityRecord.dataset == departure.DATASET))}
    return asyncio.run(read())


def _poll(factory, client, now=NOON):
    return asyncio.run(departure.poll(factory, "fixture-key", now=now, client=client))


def test_round_calls_each_source_once(client):
    factory, source = client.app.state.session_factory, Client()
    assert set(_poll(factory, source).values()) == {"ok"}
    assert source.calls == ["congestion-v1", "process-time-v1", "departure-wait-t1", "departure-wait-t2"]
    assert [item["airport_code"] for item in _rows(factory)["congestion"]["items"]] == list(departure.KAC_AIRPORTS)

    # 다음 회차는 5분 뒤다. 다른 프로세스가 바로 물어도 부르지 않는다.
    assert _poll(factory, source, NOON + timedelta(minutes=4)) is None
    assert len(source.calls) == 4
    assert _poll(factory, source, NOON + timedelta(minutes=5))

    async def calls():
        async with factory() as session:
            return dict((await session.execute(select(ProviderDailyCalls.operation, ProviderDailyCalls.calls))).all())
    assert asyncio.run(calls()) == {"15159598": 2, "15158950": 2, "15148225": 2, "15161098": 2}


def test_missing_airports_are_filled_from_the_other_operation(client):
    factory, source = client.app.state.session_factory, Client(v1=("GMP", "CJU"))
    _poll(factory, source)
    assert source.calls[:4] == ["congestion-v1", "congestion-v2", "process-time-v1", "process-time-v2"]
    assert len(_rows(factory)["process-time"]["items"]) == 5


def test_a_failed_source_keeps_its_last_value_and_never_stops_the_others(client):
    factory = client.app.state.session_factory
    _poll(factory, Client())
    later = NOON + timedelta(minutes=5)
    result = _poll(factory, Client({"congestion-v1": KrairportServerError("x")}, clock="12:05"), later)
    assert result["congestion"] == "failed" and result["process-time"] == "ok"
    row = _rows(factory)["congestion"]
    assert row["status"] == "failed" and len(row["items"]) == 5
    assert datetime.fromisoformat(row["collected_at"]) == NOON
    assert datetime.fromisoformat(row["checked_at"]) == later


def test_missing_application_is_not_a_failure_and_waits_hours(client):
    factory = client.app.state.session_factory
    source = Client({"departure-wait-t1": KrairportAuthError("SERVICE KEY IS NOT REGISTERED")})
    assert _poll(factory, source)["departure-wait-t1"] == "application_required"
    _poll(factory, source, NOON + timedelta(minutes=5))
    assert source.calls.count("departure-wait-t1") == 1
    _poll(factory, source, NOON + departure.APPLICATION_RETRY)
    assert source.calls.count("departure-wait-t1") == 2


def test_closed_airports_are_not_called(client):
    factory = client.app.state.session_factory
    night = datetime(2027, 1, 4, 2, 0, tzinfo=SEOUL_TZ)
    first = Client()
    # 처음에는 인천공항 출국장의 운영 시간을 몰라 한 번 부른다. 그때 본 시간으로 다음부터 거른다.
    _poll(factory, first, night)
    assert sorted(first.calls) == ["departure-wait-t1", "departure-wait-t2"]
    second = Client()
    assert _poll(factory, second, night + timedelta(minutes=5)) == {}
    assert second.calls == []
    assert len(_poll(factory, second, night + timedelta(hours=3))) == 4

    # 공항이 모두 비운영이라고 답하면 30분 뒤에 다시 묻는다.
    closed = Client(operating=False)
    at = night + timedelta(hours=4)
    _poll(factory, closed, at)
    _poll(factory, closed, at + timedelta(minutes=5))
    assert closed.calls.count("process-time-v1") == 1 and closed.calls.count("congestion-v1") == 2


def test_a_gate_sent_twice_keeps_the_later_time(client):
    class Twice(Client):
        async def departure_gate_waits(self, *, terminal):
            (row,) = await super().departure_gate_waits(terminal=terminal)
            return [row, row.model_copy(update={"wait_minutes": 5, "observed_at": NOON - timedelta(minutes=3)})]

    factory = client.app.state.session_factory
    _poll(factory, Twice())
    assert [gate["wait_minutes"] for gate in _rows(factory)["departure-wait-t1"]["items"]] == [60]


def test_gates_that_closed_leave_an_empty_list(client):
    factory = client.app.state.session_factory
    _poll(factory, Client())
    _poll(factory, Client(gates=False), NOON + timedelta(minutes=5))
    row = _rows(factory)["departure-wait-t1"]
    assert (row["status"], row["items"], row["gate_hours"]) == ("closed", [], {"DG2_E": "05:00~20:00"})


@pytest.mark.parametrize(("clock", "received", "expected"), [
    ("12:00", NOON, NOON.replace(minute=0)),
    ("12:10", NOON, NOON.replace(minute=10)),
    ("23:58", NOON.replace(hour=0, minute=1), NOON.replace(hour=23, minute=58) - timedelta(days=1)),
    ("25:00", NOON, None), ("", NOON, None), (None, NOON, None),
])
def test_clock_without_a_date_is_the_nearest_past(clock, received, expected):
    assert departure.observed_at(clock, received) == expected


@pytest.mark.parametrize(("hours", "hour", "expected"), [
    ("05:00~22:00", 5, True), ("05:00~22:00", 22, False), ("00:00~24:00", 3, True),
    ("20:00~02:00", 1, True), ("20:00~02:00", 12, False), ("미정", 3, True), (None, 3, True),
])
def test_gate_hours(hours, hour, expected):
    assert departure.gate_open(hours, NOON.replace(hour=hour, minute=0)) is expected


def test_airport_api_shows_basis_time_and_staleness(client, monkeypatch):
    path = "/v1/transport/airports/{}/departure"
    assert client.get(path.format("GMP")).json()["code"] == "EXPORT_NO_HISTORY"
    factory = client.app.state.session_factory
    _poll(factory, Client({"process-time-v1": KrairportAuthError("no")}))
    monkeypatch.setattr(departure, "now_utc", lambda: (NOON + timedelta(minutes=5)).astimezone(UTC))

    body = client.get(path.format("gmp")).json()
    assert body["airport_name"] and body["departure_gates"] == [] and body["process_time"] is None
    assert (body["congestion"]["overall_label"], body["congestion"]["is_stale"]) == ("보통", False)
    assert datetime.fromisoformat(body["congestion"]["observed_at"]) == NOON.replace(minute=0)
    assert [(row["name"], row["label"]) for row in body["congestion"]["sections"]] == [
        ("체크인~신분확인", "원활"), ("신분확인~보안검색", "혼잡"), ("보안검색~탑승", "보통")]
    assert {row["source"]: row["status"] for row in body["sources"]} == {"15159598": "ok", "15158950": "application_required"}

    monkeypatch.setattr(departure, "now_utc", lambda: (NOON + timedelta(minutes=14)).astimezone(UTC))
    gates = client.get(path.format("ICN")).json()["departure_gates"]
    assert [(gate["terminal"], gate["name"], gate["smart_pass_only"]) for gate in gates] == [
        ("T1", "2번 출국장 동쪽", True), ("T2", "2번 출국장 동쪽", False)]
    assert gates[0]["wait_minutes"] == 60 and gates[0]["wait_over_limit"] and gates[0]["is_stale"]

    missing = client.get(path.format("YNY"))
    assert missing.status_code == 404 and missing.json()["code"] == "AIRPORT_DEPARTURE_UNSUPPORTED"


def test_generic_page_hides_the_scheduler_values(client):
    _poll(client.app.state.session_factory, Client())
    items = client.get("/v1/transport/mobility/airport-departure").json()["items"]
    assert [item["provider_id"] for item in items] == [part.key for part in departure.PARTS]
    assert not {name for item in items for name in item} & set(departure._PRIVATE)
    assert all("is_stale" in row for item in items for row in item["items"])


def test_loop_state_tells_what_needs_an_application(client):
    factory = client.app.state.session_factory

    async def state(enabled):
        async with factory() as session:
            return await departure.loop_state(session, enabled)

    empty = asyncio.run(state(False))
    assert (empty.enabled, empty.next_run_at, empty.runs, empty.calls_today) == (False, None, [], 0)
    now = now_utc()
    _poll(factory, Client({name: KrairportAuthError("no") for name in (
        "congestion-v1", "process-time-v1", "departure-wait-t1", "departure-wait-t2")}), now)
    found = asyncio.run(state(True))
    assert found.runs[0].result == "skipped" and "신청이 필요한 자료" in found.runs[0].note
    assert found.next_run_at == now + departure.INTERVAL and found.calls_today in (2, 4)


async def test_polling_survives_errors_and_hides_the_key(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    rounds = []

    async def broken(factory, key):
        logging.getLogger("httpx").info("GET https://example.invalid/?serviceKey=fixture-private")
        rounds.append(key)
        raise RuntimeError("fixture-private")

    monkeypatch.setattr(departure, "poll", broken)
    monkeypatch.setattr(departure, "CHECK_SECONDS", 0)
    task = asyncio.create_task(departure.keep_polling(None, lambda: "fixture-private"))
    while len(rounds) < 3:
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "fixture-private" not in caplog.text and "RuntimeError" in caplog.text
    assert not [f for f in logging.getLogger("httpx").filters if f is departure._hide_keys]


def test_poll_is_off_by_default(test_settings):
    assert type(test_settings).model_fields["airport_departure_poll_enabled"].default is False
