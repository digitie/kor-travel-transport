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


def test_gates_that_closed_leave_an_empty_list(client, monkeypatch):
    """운영 시간이 지나면 부르지 않고, 닫기 전에 받은 대기 시간도 보이지 않는다."""
    factory = client.app.state.session_factory
    _poll(factory, Client())
    night, source = NOON.replace(hour=20, minute=30), Client(gates=False)
    _poll(factory, source, night)
    assert not [name for name in source.calls if name.startswith("departure-wait")]
    monkeypatch.setattr(departure, "now_utc", lambda: night)
    body = client.get("/v1/transport/airports/ICN/departure").json()
    assert body["departure_gates"] == [] and {row["status"] for row in body["sources"]} == {"closed"}


def test_empty_answer_while_a_gate_should_be_open_is_a_failure(client, monkeypatch):
    factory = client.app.state.session_factory
    _poll(factory, Client())
    later = NOON + timedelta(minutes=5)
    assert _poll(factory, Client(gates=False), later)["departure-wait-t1"] == "failed"
    row = _rows(factory)["departure-wait-t1"]
    assert row["items"][0]["wait_minutes"] == 60 and datetime.fromisoformat(row["collected_at"]) == NOON
    monkeypatch.setattr(departure, "now_utc", lambda: NOON + timedelta(minutes=20))
    body = client.get("/v1/transport/airports/ICN/departure").json()
    assert [gate["is_stale"] for gate in body["departure_gates"]] == [True, True]
    assert {row["status"] for row in body["sources"]} == {"failed"}


def test_first_empty_answer_is_closed_because_hours_are_unknown(client):
    factory = client.app.state.session_factory
    assert _poll(factory, Client(gates=False))["departure-wait-t1"] == "closed"


def test_hours_of_a_gate_that_disappeared_are_forgotten():
    hours = {"gate_hours": {"DG9_E": "00:00~24:00"}, "gate_seen": {}}
    assert departure.resting(hours, NOON) is False and departure.resting({}, NOON) is False


def test_a_gate_unseen_for_a_week_no_longer_keeps_the_airport_open(client):
    class AllDay(Client):
        async def departure_gate_waits(self, *, terminal):
            (row,) = await super().departure_gate_waits(terminal=terminal)
            return [row, row.model_copy(update={"gate_id": "DG9_E", "operating_hours": "00:00~24:00"})]

    factory = client.app.state.session_factory
    _poll(factory, AllDay())
    _poll(factory, Client(), NOON + timedelta(days=6))
    assert set(_rows(factory)["departure-wait-t1"]["gate_hours"]) == {"DG2_E", "DG9_E"}
    _poll(factory, Client(), NOON + timedelta(days=8))
    assert set(_rows(factory)["departure-wait-t1"]["gate_hours"]) == {"DG2_E"}


def test_refusal_after_success_is_a_failure(client, caplog):
    factory = client.app.state.session_factory
    _poll(factory, Client())
    later = NOON + timedelta(minutes=5)
    source = Client({"congestion-v1": KrairportAuthError("DEADLINE HAS EXPIRED")})
    assert _poll(factory, source, later)["congestion"] == "failed"
    assert "congestion refused error=KrairportAuthError" in caplog.text and "EXPIRED" not in caplog.text
    assert len(_rows(factory)["congestion"]["items"]) == 5
    # 다음 회차에도 다시 묻는다. 여섯 시간을 쉬지 않는다.
    _poll(factory, source, later + departure.INTERVAL)
    assert source.calls.count("congestion-v1") == 2


def test_airport_missing_in_both_operations_keeps_its_last_value(client, monkeypatch, caplog):
    class Short(Client):
        def _codes(self, operation):
            return ("GMP", "PUS", "TAE", "CJU")

    factory = client.app.state.session_factory
    _poll(factory, Client())
    later = NOON + timedelta(minutes=20)
    assert _poll(factory, Short(clock="12:20"), later)["congestion"] == "ok"
    assert "congestion airports missing=CJJ" in caplog.text
    monkeypatch.setattr(departure, "now_utc", lambda: later)
    kept = client.get("/v1/transport/airports/CJJ/departure").json()["congestion"]
    assert kept["is_stale"] and datetime.fromisoformat(kept["collected_at"]) == NOON and kept["overall_level"] == 2
    assert client.get("/v1/transport/airports/GMP/departure").json()["congestion"]["is_stale"] is False

    async def note():
        async with factory() as session:
            return (await departure.loop_state(session, True)).runs[0].note
    assert asyncio.run(note()) == "응답에 없어 직전 값을 둔 공항 CJJ"


def test_second_operation_may_fail_without_losing_the_first(client):
    factory = client.app.state.session_factory
    source = Client({"congestion-v2": KrairportServerError("x")}, v1=("GMP", "CJU"))
    assert _poll(factory, source)["congestion"] == "ok"
    assert [item["airport_code"] for item in _rows(factory)["congestion"]["items"]] == ["GMP", "CJU"]


def _congestion(factory):
    return datetime.fromisoformat(_rows(factory)["congestion"]["items"][0]["observed_at"])


def test_a_stopped_clock_never_becomes_today(client):
    factory = client.app.state.session_factory
    first = NOON.replace(minute=0)
    _poll(factory, Client())
    # 밤을 지나 다음 날에도 같은 시각을 준다. 그 시각 무렵에도 어제 값이다.
    for hours in (6, 20, 23.9, 24, 48):
        _poll(factory, Client(), NOON + timedelta(hours=hours))
        assert _congestion(factory) == first


def test_the_same_clock_on_another_day_is_new_only_when_something_else_changed(client):
    class Busier(Client):
        async def airport_congestion(self, *, operation):
            return [row.model_copy(update={"overall_level": 4}) for row in await super().airport_congestion(operation=operation)]

    factory, first = client.app.state.session_factory, NOON.replace(minute=0)
    _poll(factory, Client())
    # 하루 동안 한 번도 받지 못했다. 값까지 같으면 가를 수 없어 오래된 쪽으로 둔다.
    _poll(factory, Client(), NOON + timedelta(days=1))
    assert _congestion(factory) == first
    _poll(factory, Busier(), NOON + timedelta(days=2))
    assert _congestion(factory) == first + timedelta(days=2)
    # 사이에 다른 시각이 한 번이라도 오면 다음 날의 같은 시각은 새 값이다.
    _poll(factory, Busier(clock="12:10"), NOON + timedelta(days=2, minutes=10))
    _poll(factory, Busier(), NOON + timedelta(days=3))
    assert _congestion(factory) == first + timedelta(days=3)


def test_a_source_that_only_fails_since_approval_gets_an_age(client):
    factory = client.app.state.session_factory

    def age(now):
        return departure.age_seconds(departure.PARTS[0], _rows(factory)["congestion"], now)

    # 승인 전에는 조용하다.
    _poll(factory, Client({"congestion-v1": KrairportAuthError("no")}))
    assert age(NOON + timedelta(hours=5)) is None
    # 승인된 뒤 처음부터 오류만 난다. 첫 실패부터 센다.
    first, broken = NOON + departure.APPLICATION_RETRY, {"congestion-v1": KrairportServerError("x")}
    _poll(factory, Client(broken), first)
    _poll(factory, Client(broken), first + timedelta(minutes=30))
    assert age(first + timedelta(minutes=40)) == 2400
    # 다시 미승인이라고 답하면 조용해지고, 한 번 받으면 받은 때부터 센다.
    _poll(factory, Client({"congestion-v1": KrairportAuthError("no")}), first + timedelta(minutes=45))
    assert age(first + timedelta(hours=2)) is None
    _poll(factory, Client(), first + timedelta(days=1))
    assert _rows(factory)["congestion"]["status"] == "ok"


def test_a_time_far_ahead_of_now_is_not_trusted():
    def stale(minutes):
        return departure._with_freshness({"observed_at": (NOON + timedelta(minutes=minutes)).isoformat()}, None, NOON)["is_stale"]
    assert [stale(minutes) for minutes in (-16, -15, 0, 10, 11)] == [True, False, False, False, True]


def test_age_leaves_out_closing_hours(client):
    congestion, gates = departure.PARTS[0], departure.PARTS[2]
    last = NOON.replace(hour=22, minute=55)
    state = {"collected_at": last.isoformat()}
    assert departure.age_seconds(congestion, {}, NOON) is None
    # 밤새 쉰 여섯 시간은 들지 않는다.
    assert departure.age_seconds(congestion, state, last + timedelta(hours=6)) <= 600
    assert departure.age_seconds(congestion, state, last + timedelta(hours=7)) > 3000
    assert departure.age_seconds(congestion, {"collected_at": NOON.isoformat()}, NOON + timedelta(minutes=31)) == 1800
    # 모두 비운영이라고 답해 30분 뒤에 다시 묻기로 한 동안도 들지 않는다.
    waiting = {"collected_at": NOON.isoformat(), "next_call_at": (NOON + departure.CLOSED_RETRY).isoformat()}
    assert departure.age_seconds(congestion, waiting, NOON + timedelta(minutes=40)) == 600
    hours = {"collected_at": NOON.isoformat(), "gate_hours": {"DG2_E": "05:00~13:03"}}
    assert departure.age_seconds(gates, hours, NOON + timedelta(hours=10)) <= 3600
    assert departure.age_seconds(gates, {"collected_at": NOON.isoformat()}, NOON + timedelta(days=30)) == 86400

    factory = client.app.state.session_factory
    _poll(factory, Client({"process-time-v1": KrairportAuthError("no")}), now_utc())

    async def ages():
        async with factory() as session:
            return await departure.ages(session)
    assert "process-time" not in asyncio.run(ages())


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
