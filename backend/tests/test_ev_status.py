"""충전기 상태 받기와 지도 조회. 외부 연결 없이 합성 응답으로 본다."""

import asyncio
import logging
import random
import time
from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import text
from test_transport_valkey import Memory

from app.core.time_utils import SEOUL_TZ, now_utc
from app import ev_map, ev_stations
from app.mobility import publish
from app.services import ev_status, transport_valkey as vk
from app.services.ev_values import summary

KEY = "secret-key-value"
MAP = "/v1/transport/ev/map"
SEARCH = "/v1/transport/ev/search"
KOREA = dict(min_longitude=124, min_latitude=32, max_longitude=132, max_latitude=40)


def stamp(at):
    return at.astimezone(SEOUL_TZ).strftime("%Y%m%d%H%M%S")


def station(sid, *kws, lng=127.0, lat=37.5, status="2", at="20261225000000", name=None):
    return summary(dict(
        provider_id=sid, name=name or f"충전소 {sid}", address="서울 중구 세종대로", operator="공단", hours=None,
        longitude=lng, latitude=lat,
        chargers=[dict(id=f"{i:02}", kind="04", kw=kw, status=status, updated=at) for i, kw in enumerate(kws or (100,), 1)],
    ))


async def ledger(factory, *items, at=None, received=None):
    at = at or now_utc()
    async with factory.begin() as session:
        await publish(session, "ev", list(items), at)
        await ev_status.publish_stations(session, list(items), at, received)


class Source:
    """상태 조회의 응답. `rows`를 쪽으로 나눠 준다."""

    def __init__(self, *rows, size=9999, total=None, error=None):
        self.rows, self.size, self.total, self.error, self.seen = rows, size, total, error, []
        self.gate = None

    async def __call__(self, request):
        self.seen.append(request)
        if self.gate is not None:
            await self.gate.wait()
        if self.error:
            raise self.error
        page = int(request.url.params["pageNo"])
        part = self.rows[(page - 1) * self.size:page * self.size]
        body = "".join(f"<item><statId>{s}</statId><chgerId>{c}</chgerId><stat>{v}</stat><statUpdDt>{t}</statUpdDt></item>"
                       for s, c, v, t in part)
        total = len(self.rows) if self.total is None else self.total
        return httpx.Response(200, text=(
            f"<response><header><resultCode>00</resultCode><totalCount>{total}</totalCount>"
            f"<pageNo>{page}</pageNo></header><body><items>{body}</items></body></response>"))

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


async def feed(factory):
    async with factory() as session:
        return (await session.execute(text("SELECT * FROM ev_status_feed WHERE id = 1"))).mappings().one()


async def set_feed(factory, **values):
    async with factory.begin() as session:
        await session.execute(text(
            f"UPDATE ev_status_feed SET {', '.join(f'{k} = :{k}' for k in values)} WHERE id = 1"), values)


async def poll(factory, source):
    return await ev_status.poll(factory, KEY, client=source.client())


async def again(factory, source, **values):
    """때가 된 것으로 하고 다시 받는다."""
    await set_feed(factory, due_at=None, **values)
    return await poll(factory, source)


async def runs(factory):
    async with factory() as session:
        return await ev_status.recent_runs(session)


@pytest.fixture
def factory(client):
    return client.app.state.session_factory


async def test_round_updates_counts_without_moving_generation(client, factory):
    await ledger(factory, station("A", 100, 50, 7, None), station("B", 100))
    before = client.get("/v1/transport/ev/stations").json()
    source = Source(("A", "01", "3", "20261225010000"), ("A", "02", "2", "20261225010000"),
                    ("없는", "01", "3", "20261225010000"), size=2)
    source.rows = (*source.rows[:2], ("Z", "01", "3", "20261225010000"), ("B", "01", "3", "20261224000000"))
    assert await poll(factory, source) == "ok"
    assert [r.url.params["pageNo"] for r in source.seen] == ["1", "2"]
    assert {r.url.params["period"] for r in source.seen} == {"10"}
    after = client.get("/v1/transport/ev/stations").json()
    assert (after["generation"], after["collected_at"]) == (before["generation"], before["collected_at"])
    a, b = after["items"]
    assert (a["available"], b["available"]) == (3, 1)  # B의 상태는 이미 받은 것보다 늦지 않다.
    assert a["chargers"][0]["status_name"] == "충전 중" and a["chargers"][0]["updated"] == "20261225010000"
    assert after["status_received_at"] > before["status_received_at"]
    found = client.get(MAP, params=dict(KOREA, zoom=7)).json()
    assert found["counts"] == dict(stations=2, chargers=5, available=4)
    run, = await runs(factory)
    assert (run.outcome, run.calls, run.received, run.changed, run.error) == ("ok", 2, 4, 2, None)
    assert run.finished_at is not None
    # 아직 때가 되지 않았으면 부르지 않는다.
    assert await poll(factory, source) is None and len(source.seen) == 2


async def test_same_second_conflict_hides_the_charger(client, factory):
    await ledger(factory, station("A", 100))
    at = "20261225010000"
    assert await poll(factory, Source(("A", "01", "2", at), ("A", "01", "3", at))) == "ok"
    item = client.get("/v1/transport/ev/stations/A").json()["item"]
    assert item["available"] == 0 and item["chargers"][0]["status"] is None
    assert await again(factory, Source(("A", "01", "2", at))) == "ok"
    assert client.get("/v1/transport/ev/stations/A").json()["item"]["available"] == 0
    assert await again(factory, Source(("A", "01", "2", "20261225010001"))) == "ok"
    assert client.get("/v1/transport/ev/stations/A").json()["item"]["available"] == 1


async def test_contiguity(factory):
    await ledger(factory, station("A"))
    source = Source()
    now = now_utc()
    # 9분 안이면 이어진다.
    old = now - timedelta(minutes=8, seconds=50)
    assert await again(factory, source, status_received_at=old, last_round_at=old, contiguous_since=old) == "ok"
    row = await feed(factory)
    assert row["status_received_at"] == row["last_round_at"] > now - timedelta(seconds=1) and row["contiguous_since"] == old
    # 넘으면 받은 시각이 멈춘다. 그 뒤에 이어 받아도 되살아나지 않는다.
    gap = now - timedelta(minutes=9, seconds=10)
    assert await again(factory, source, status_received_at=gap, last_round_at=gap, contiguous_since=gap) == "ok"
    broken = await feed(factory)
    assert broken["status_received_at"] == gap and broken["contiguous_since"] == broken["last_round_at"] > gap
    assert await again(factory, source) == "ok"
    row = await feed(factory)
    assert row["status_received_at"] == gap and row["contiguous_since"] == broken["contiguous_since"]
    # 이어진 뒤에 시작한 전량은 되살린다.
    full = now_utc()
    assert await again(factory, source) == "ok"
    last = (await feed(factory))["last_round_at"]
    await ledger(factory, station("A"), at=full)
    assert (await feed(factory))["status_received_at"] == last > full


async def test_full_publication_keeps_later_status(client, factory):
    await ledger(factory, station("A", 100, 50), station("B"))
    assert await poll(factory, Source(("A", "01", "3", "20261225020000"))) == "ok"
    revision = (await feed(factory))["revision"]
    full = now_utc()
    tail = full + timedelta(minutes=7)
    await ledger(factory, station("A", 100, 50, at="20261225010000"), station("C", 7), at=full, received=tail)
    row = await feed(factory)
    assert row["status_received_at"] == tail and row["revision"] == revision + 1
    async with factory() as session:
        found = (await session.execute(text(
            "SELECT station_id, charger_id, status, updated FROM ev_charger_status ORDER BY 1, 2"))).all()
        assert [tuple(r) for r in found] == [
            ("A", "01", "3", "20261225020000"), ("A", "02", "2", "20261225010000"), ("C", "01", "2", "20261225000000")]
        assert (await session.execute(text(
            "SELECT station_id, slow_available, fast_available, rapid_available FROM ev_stations ORDER BY 1"))).all() == [
            ("A", 0, 1, 0), ("C", 1, 0, 0)]


class Whole:
    """전량과 상태 조회의 응답. 전량 한 쪽마다 시계를 `seconds`만큼 돌린다."""

    def __init__(self, monkeypatch, *, ago, pages=54, seconds=15):
        self.now = self.at = now_utc() - ago
        self.pages, self.seconds, self.recent, self.asked, self.errors = pages, seconds, {}, [], []
        self.old = (self.at - timedelta(hours=1)).astimezone(SEOUL_TZ).strftime("%Y%m%d%H%M%S")
        monkeypatch.setattr("app.services.ev_collection.now_utc", lambda: self.now)

    async def __call__(self, request):
        page = int(request.url.params["pageNo"])
        head = f"<resultCode>00</resultCode><pageNo>{page}</pageNo>"
        if request.url.path.endswith("getChargerStatus"):
            self.asked.append(self.now - self.at)
            if self.errors:
                raise self.errors.pop(0)
            rows = self.recent.get(len(self.asked), ())
            body = "".join(f"<item><statId>{s}</statId><chgerId>01</chgerId><stat>{v}</stat><statUpdDt>{t}</statUpdDt></item>"
                           for s, v, t in rows)
            return httpx.Response(200, text=f"<r>{head}<totalCount>{len(rows)}</totalCount><items>{body}</items></r>")
        self.now += timedelta(seconds=self.seconds)
        return httpx.Response(200, text=(
            f"<r>{head}<totalCount>{self.pages}</totalCount><items><item><statId>S{page}</statId><chgerId>01</chgerId>"
            f"<statNm>충전소</statNm><output>100</output><stat>2</stat><statUpdDt>{self.old}</statUpdDt></item></items></r>"))

    async def collect(self, factory):
        from app.services.ev_collection import stations

        return await stations(factory, KEY, self.at, client=httpx.AsyncClient(transport=httpx.MockTransport(self)))


async def spent(factory):
    async with factory() as session:
        return await session.scalar(text("SELECT coalesce(sum(calls), 0) FROM ev_daily_budget"))


async def shown(factory):
    async with factory() as session:
        return {r[0]: (r[1], r[2]) for r in await session.execute(text(
            "SELECT station_id, status, updated FROM ev_charger_status"))}


async def test_slow_first_full_connects_to_the_rounds_by_itself(factory, monkeypatch):
    """처음 켤 때는 회차가 없다. 전량이 13분 30초, 게시가 4분 걸려도 다음 회차가 바로 이어진다."""
    whole = Whole(monkeypatch, ago=timedelta(minutes=17, seconds=30))
    changed = stamp(whole.at + timedelta(minutes=3))
    whole.recent[1] = [("S1", "3", changed)]
    items, received = await whole.collect(factory)
    assert whole.asked == [timedelta(minutes=7), timedelta(minutes=13, seconds=30)]
    assert received == whole.at + timedelta(minutes=13, seconds=30)
    # 상태를 이어 받은 두 번도 앱의 하루 호출 수에 들어간다.
    assert await spent(factory) == 54 + 2
    await ledger(factory, *items, at=whole.at, received=received)
    assert (await feed(factory))["status_received_at"] == received
    assert (await shown(factory))["S1"] == ("3", changed)
    assert await poll(factory, Source()) == "ok"
    row = await feed(factory)
    assert row["status_received_at"] == row["last_round_at"] > received


async def test_broken_rounds_during_a_full_are_joined(factory, monkeypatch):
    """전량 도중에 회차가 끊겼다가 다시 이어져도, 전량이 그 앞까지 받았으면 빈틈이 없다."""
    await ledger(factory, station("S1"), at=now_utc() - timedelta(days=1))
    whole = Whole(monkeypatch, ago=timedelta(minutes=15))
    items, received = await whole.collect(factory)
    late = received + timedelta(minutes=1)
    gone = whole.at - timedelta(minutes=30)
    await set_feed(factory, status_received_at=gone, contiguous_since=received - timedelta(minutes=2), last_round_at=late)
    await ledger(factory, *items, at=whole.at, received=received)
    assert (await feed(factory))["status_received_at"] == late
    # 회차가 9분 넘게 뒤에 시작했으면 그 사이를 받은 곳이 없다.
    await set_feed(factory, status_received_at=gone, contiguous_since=received + timedelta(minutes=9, seconds=1),
                   last_round_at=received + timedelta(minutes=10))
    await ledger(factory, *items, at=whole.at + timedelta(seconds=1), received=received)
    assert (await feed(factory))["status_received_at"] == received


@pytest.mark.parametrize("before,asked,minutes", [(840, 0, 0), (812, 0, 0), (811, 1, 7), (785, 1, 7), (784, 2, 13.5)])
async def test_full_finishes_when_the_status_share_is_spent(factory, monkeypatch, before, asked, minutes):
    """상태의 몫 840회를 다 쓰면 전량 중의 상태만 멈춘다. 전량은 남겨 둔 60회로 끝난다."""
    whole = Whole(monkeypatch, ago=timedelta(minutes=14))
    async with factory.begin() as session:
        await session.execute(text("INSERT INTO ev_daily_budget VALUES (:day, :calls)"),
                              {"day": now_utc().astimezone(SEOUL_TZ).date(), "calls": before})
    items, received = await whole.collect(factory)
    assert len(items) == 54 and await spent(factory) <= 900
    assert received - whole.at == timedelta(minutes=minutes)
    assert len(whole.asked) == asked
    await ledger(factory, *items, at=whole.at, received=received)
    assert (await feed(factory))["status_received_at"] == received


async def test_failed_status_during_a_full_is_retried_in_time(factory, monkeypatch):
    whole = Whole(monkeypatch, ago=timedelta(minutes=14))
    whole.errors = [httpx.ConnectError("x"), httpx.ConnectError("x")]
    _, received = await whole.collect(factory)
    assert whole.asked == [timedelta(seconds=s) for s in (420, 450, 480, 810)]
    assert received == whole.at + timedelta(minutes=13, seconds=30)
    # 9분 안에 한 번도 받지 못하면 이어졌다고 하지 않고 더 부르지도 않는다.
    whole = Whole(monkeypatch, ago=timedelta(minutes=14))
    whole.errors = [httpx.ConnectError("x")] * 9
    items, received = await whole.collect(factory)
    assert received == whole.at and len(items) == 54 and len(whole.asked) == 5


async def test_older_status_never_replaces_newer(factory, monkeypatch):
    """전량, 전량 중의 상태, 5분 회차가 같은 충전기를 다른 때에 본다. 순서와 상관없이 가장 늦은 상태가 남는다."""
    whole = Whole(monkeypatch, ago=timedelta(minutes=14))
    t = [stamp(whole.at + timedelta(minutes=m)) for m in range(10)]
    await ledger(factory, *(station(f"S{i}", at=whole.old) for i in range(1, 6)), at=whole.at - timedelta(days=1))
    # S1: 회차가 더 늦다. S2: 전량 중의 상태가 더 늦다. S3: 같은 시각에 다르다. S4: 뒤에 받은 응답에 옛 상태가 왔다.
    whole.recent = {1: [("S1", "2", t[2]), ("S2", "3", t[5]), ("S3", "2", t[4]), ("S4", "3", t[6])],
                    2: [("S4", "2", t[1])]}
    assert await poll(factory, Source(("S1", "01", "3", t[6]), ("S2", "01", "2", t[3]), ("S3", "01", "3", t[4]))) == "ok"
    items, received = await whole.collect(factory)
    await ledger(factory, *items, at=whole.at, received=received)
    expected = {"S1": ("3", t[6]), "S2": ("3", t[5]), "S3": (None, t[4]), "S4": ("3", t[6]), "S5": ("2", whole.old)}
    found = await shown(factory)
    assert {k: found[k] for k in expected} == expected
    # 게시 뒤의 회차가 옛 상태를 가져와도 그대로다.
    assert await again(factory, Source(*((s, "01", "2", t[1]) for s in ("S1", "S2", "S3", "S4")))) == "ok"
    found = await shown(factory)
    assert {k: found[k] for k in expected} == expected
    async with factory() as session:
        assert (await session.execute(text(
            "SELECT station_id, rapid_available FROM ev_stations WHERE station_id < 'S6' AND length(station_id) = 2"
            " ORDER BY 1"))).all() == [("S1", 0), ("S2", 0), ("S3", 0), ("S4", 0), ("S5", 1)]


async def test_rounds_run_while_a_full_is_loaded(factory, monkeypatch):
    """전량을 옮겨 담는 긴 시간에는 회차를 막지 않는다. 그 회차의 상태는 뒤이은 게시에도 남는다."""
    await ledger(factory, station("A"), station("B"))
    loaded, go = asyncio.Event(), asyncio.Event()
    load = ev_status._stage_chunk

    async def slow(session, items):
        await load(session, items)
        loaded.set()
        await go.wait()

    monkeypatch.setattr(ev_status, "_stage_chunk", slow)
    publishing = asyncio.create_task(ledger(factory, station("A"), station("B")))
    await asyncio.wait_for(loaded.wait(), 30)
    try:
        assert await asyncio.wait_for(poll(factory, Source(("A", "01", "3", "20261225010000"))), 30) == "ok"
        assert not publishing.done()
    finally:
        go.set()
    await publishing
    assert (await shown(factory))["A"] == ("3", "20261225010000")


async def test_nothing_is_called_before_the_first_full(factory):
    source = Source()
    assert await poll(factory, source) is None and not source.seen


async def test_only_one_process_receives(factory):
    await ledger(factory, station("A"))
    source = Source(("A", "01", "3", "20261225010000"))
    source.gate = asyncio.Event()
    first = asyncio.create_task(poll(factory, source))
    while not source.seen:
        await asyncio.sleep(0.01)
    others = [await poll(factory, source) for _ in range(3)]
    source.gate.set()
    assert await first == "ok" and others == [None] * 3 and len(source.seen) == 1


async def test_cancel_hands_over_at_once(factory):
    await ledger(factory, station("A"))
    source = Source()
    source.gate = asyncio.Event()
    task = asyncio.create_task(poll(factory, source))
    while not source.seen:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await feed(factory))["lease_owner"] is None
    assert await poll(factory, Source()) == "ok"
    assert [r.outcome for r in await runs(factory)] == ["ok", "interrupted"]


async def test_killed_process_is_replaced_and_cannot_write(factory):
    await ledger(factory, station("A"))
    source = Source(("A", "01", "3", "20261225010000"))
    source.gate = asyncio.Event()
    stuck = asyncio.create_task(poll(factory, source))
    while not source.seen:
        await asyncio.sleep(0.01)
    # 끝을 알리지 못하고 죽은 것과 같다. 임대가 남아 있는 동안은 기다린다.
    assert await poll(factory, Source()) is None
    await set_feed(factory, lease_until=now_utc() - timedelta(seconds=1))
    assert await poll(factory, Source()) == "ok"
    source.gate.set()
    assert await stuck == "interrupted"
    async with factory() as session:
        assert await session.scalar(text("SELECT status FROM ev_charger_status")) == "2"
    assert [r.outcome for r in await runs(factory)] == ["ok", "interrupted"]


async def test_failures_back_off_and_hide_the_key(factory, caplog):
    await ledger(factory, station("A"))
    caplog.set_level(logging.DEBUG)
    waits = []
    for _ in range(4):
        assert await again(factory, Source(error=httpx.ConnectError(f"serviceKey={KEY}"))) == "failed"
        waits.append(round(((await feed(factory))["due_at"] - now_utc()).total_seconds(), -1))
    assert waits == [30, 90, 300, 300]
    assert {r.error for r in await runs(factory)} == {"ConnectError"}
    assert KEY not in caplog.text
    assert await again(factory, Source()) == "ok"
    assert (await feed(factory))["failures"] == 0
    for bad in (Source(("A", "01", "대기", "20261225010000")), Source(("A/", "01", "2", "20261225010000"))):
        assert await again(factory, bad) == "failed"


async def test_budget_leaves_the_full_collection_share(factory):
    from app.services.ev_collection import reserve

    await ledger(factory, station("A"))
    day = now_utc().astimezone(SEOUL_TZ).date()
    async with factory.begin() as session:
        await session.execute(text("INSERT INTO ev_daily_budget VALUES (:day, 839)"), {"day": day})
    source = Source(*[("A", "01", "2", "20261225010000")] * 2, size=1)
    assert await poll(factory, source) == "budget" and len(source.seen) == 1
    due = (await feed(factory))["due_at"].astimezone(SEOUL_TZ)
    assert (due.date(), due.hour, due.minute) == (day + timedelta(days=1), 0, 0)
    assert await poll(factory, source) is None
    for _ in range(60):
        await reserve(factory)
    with pytest.raises(RuntimeError):
        await reserve(factory)


def test_interval_grows_only_as_far_as_the_day_needs():
    midnight = now_utc().astimezone(SEOUL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)

    def minutes(at, pages, used):
        return ev_status._next_interval(at, pages, used).total_seconds() / 60

    assert [minutes(midnight, pages, pages) for pages in (1, 2, 3, 4, 5, 9)] == [5, 5, 6, 7, 8, 8]
    assert minutes(midnight + timedelta(hours=20), 3, 600) == 5
    # 하루를 3쪽으로 받아도 몫 안에서 끝난다.
    at, used = midnight, 0
    while at < midnight + timedelta(days=1):
        used += 3
        at += ev_status._next_interval(at, 3, used)
    assert used <= ev_status.DAILY_CALLS


async def test_long_interval_survives_one_quick_failure_but_not_a_slow_one(client, factory):
    """8분 간격에서는 바로 다시 받아야 이어진다. 놓치면 대기 수를 숨기고, 전량 한 번으로 되살린다."""
    await ledger(factory, station("A"), at=now_utc() - timedelta(days=2))
    down, up = Source(error=httpx.ConnectError("끊김")), Source()

    async def shift(minutes):
        """앞 회차가 그만큼 전에 시작한 것으로 한다."""
        at = now_utc() - timedelta(minutes=minutes)
        await set_feed(factory, last_round_at=at, status_received_at=at, contiguous_since=at)
        return at

    await shift(8)
    assert await again(factory, down) == "failed"
    await shift(8.6)  # 30초 뒤에 다시 부른다.
    assert await again(factory, up) == "ok"
    row = await feed(factory)
    assert row["status_received_at"] == row["last_round_at"]

    await shift(8)
    assert await again(factory, down) == "failed"
    lost = await shift(10.4)  # 상한까지 끌다 실패했다.
    assert await again(factory, up) == "ok"
    shown = client.get("/v1/transport/ev/stations").json()["status_received_at"]
    assert datetime.fromisoformat(shown) == lost
    assert not await ev_status.claim_recovery(factory)  # 30분이 지나 대기 수를 숨길 때부터다.
    await set_feed(factory, status_received_at=now_utc() - timedelta(minutes=31))
    async with factory() as session:
        assert (await ev_status.freshness(session))[0] > ev_status.STALE_AFTER.total_seconds()
    assert await ev_status.claim_recovery(factory)
    await ledger(factory, station("A"), at=now_utc())
    assert await again(factory, up) == "ok"
    row = await feed(factory)
    assert row["status_received_at"] == row["last_round_at"]


async def test_recovery_once_a_day(factory):
    now = now_utc()
    await ledger(factory, station("A"), at=now - timedelta(days=2))
    assert not await ev_status.claim_recovery(factory)
    broken = dict(status_received_at=now - timedelta(minutes=31), last_round_at=now)
    await set_feed(factory, **{**broken, "last_round_at": now - timedelta(minutes=31)})
    assert not await ev_status.claim_recovery(factory)  # 원천이 답하지 않으면 전량도 받지 못한다.
    await set_feed(factory, **broken)
    assert await ev_status.claim_recovery(factory)
    assert not await ev_status.claim_recovery(factory)
    await set_feed(factory, recovery_on=(now - timedelta(days=1)).astimezone(SEOUL_TZ).date())
    assert await ev_status.claim_recovery(factory)
    # 오늘 이미 전량을 받았으면 하지 않는다.
    await ledger(factory, station("A"), at=now)
    await set_feed(factory, **broken, recovery_on=None)
    assert not await ev_status.claim_recovery(factory)


async def test_loop_survives_errors(factory, monkeypatch):
    calls = []

    async def broken(*_args):
        calls.append(1)
        raise RuntimeError(KEY)

    monkeypatch.setattr(ev_status, "poll", broken)
    monkeypatch.setattr(ev_status, "CHECK_SECONDS", 0.01)
    task = asyncio.create_task(ev_status.keep_polling(factory, lambda: KEY))
    while len(calls) < 3:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_map_counts_match_a_direct_count(client, factory):
    pick = random.Random(7)
    items = [station(f"S{i:04}", *[pick.choice((7, 50, 100, None)) for _ in range(pick.randint(1, 4))],
                     lng=round(pick.uniform(126, 128), 5), lat=round(pick.uniform(36, 38), 5),
                     status=pick.choice(("2", "3"))) for i in range(700)]
    items.append(dict(station("NOWHERE"), longitude=None, latitude=None))
    await ledger(factory, *items)
    level = {"slow": lambda kw: kw is not None and kw < 40, "fast": lambda kw: kw is not None and 40 <= kw < 100,
             "rapid": lambda kw: kw is not None and kw >= 100}
    for speeds in ((), ("slow",), ("fast", "rapid")):
        for west, east in ((124, 132), (126.5, 127), (126.5, 126.6), (130, 131)):
            box = dict(min_longitude=west, max_longitude=east, min_latitude=36.5, max_latitude=37.5)
            expected = []
            for item in items:
                if item["longitude"] is None or not (west <= item["longitude"] <= east and 36.5 <= item["latitude"] <= 37.5):
                    continue
                chosen = [c for c in item["chargers"] if not speeds or any(level[s](c["kw"]) for s in speeds)]
                if chosen:
                    expected.append((item, len(chosen), sum(c["status"] == "2" for c in chosen)))
            found = client.get(MAP, params=dict(box, zoom=9, **({"speed": ",".join(speeds)} if speeds else {}))).json()
            assert found["counts"] == dict(stations=len(expected), chargers=sum(e[1] for e in expected),
                                           available=sum(e[2] for e in expected))
            if len(expected) <= 300:
                assert not found["clusters"]
                assert {(i["station_id"], i["total"], i["available"]) for i in found["items"]} == {
                    (e[0]["provider_id"], e[1], e[2]) for e in expected}
            else:
                assert not found["items"] and 0 < len(found["clusters"]) <= 300
                # 가장자리의 칸은 범위 밖의 곳까지 센다. 범위의 합은 `counts`가 정확하다.
                inside = sum(c["count"] for c in found["clusters"])
                assert inside >= len(expected)
            center = ((west + east) / 2, 37.0)
            near = sorted(expected, key=lambda e: ((e[0]["longitude"] - center[0]) * 0.7986) ** 2 + (e[0]["latitude"] - 37) ** 2)
            assert [i["station_id"] for i in found["nearest"]] == [e[0]["provider_id"] for e in near[:20]]


async def test_map_switches_at_300(client, factory):
    items = [station(f"S{i:03}", lng=127 + i / 1000) for i in range(301)]
    await ledger(factory, *items[:300])
    found = client.get(MAP, params=dict(KOREA, zoom=8)).json()
    assert len(found["items"]) == 300 and not found["clusters"]
    await ledger(factory, *items)
    found = client.get(MAP, params=dict(KOREA, zoom=20)).json()
    assert not found["items"] and sum(c["count"] for c in found["clusters"]) == 301 and len(found["nearest"]) == 20


def bodies(client):
    """지도와 검색의 답 여럿. 저장소를 켠 답과 끈 답을 견준다."""
    asks = [(MAP, dict(min_longitude=w, max_longitude=e, min_latitude=36.1, max_latitude=37.9, zoom=zoom, **speed))
            for w, e in ((126, 128), (126.03, 128), (126.9, 127)) for zoom in (6, 9, 13) for speed in ({}, {"speed": "slow,rapid"})]
    asks += [(SEARCH, dict(q=q, **speed)) for q in ("충전소 s01", "공단", "없는말") for speed in ({}, {"speed": "fast"})]
    answers = [client.get(path, params=params) for path, params in asks]
    assert {a.status_code for a in answers} == {200}
    return [a.content for a in answers]


def scattered(count=700, **values):
    pick = random.Random(11)
    return [station(f"S{i:04}", *[pick.choice((7, 50, 100)) for _ in range(2)], lng=round(pick.uniform(126, 128), 5),
                    lat=round(pick.uniform(36, 38), 5), status=pick.choice("23"), **values) for i in range(count)]


@pytest.fixture
def shared(client):
    """켜고 끄는 저장소. 시험용 서버의 자료를 함께 준다."""
    memory = Memory()
    store = vk.Store(memory, b"synthetic")

    def switch(on):
        client.app.state.transport_store = store if on else None

    yield memory, store, switch
    switch(False)


async def test_valkey_answers_match_postgres(client, factory, shared):
    memory, _, switch = shared
    await ledger(factory, *scattered())
    plain = bodies(client)
    switch(True)
    assert bodies(client) == plain and memory.data
    size = len(memory.data)
    assert bodies(client) == plain and len(memory.data) == size
    assert all("충전소".encode() not in key and b"126" not in key for key in memory.data)
    # 상태만 바뀌면 타일과 검색 결과는 그대로 쓰고 범위의 합만 새로 쓴다.
    assert await poll(factory, Source(*[(f"S{i:04}", "01", "3", "20261225010000") for i in range(0, 700, 2)])) == "ok"
    changed = bodies(client)
    assert changed != plain and 0 < len(memory.data) - size <= 12
    switch(False)
    assert bodies(client) == changed
    # 전량을 다시 받으면 앞 세대의 값은 남아 있어도 찾지 않는다.
    await ledger(factory, *scattered(500))
    replaced = bodies(client)
    switch(True)
    assert bodies(client) == replaced and bodies(client) == replaced
    # 표를 내렸다 올리면 상태 번호가 되돌아간다. 받은 시각이 달라 남은 키를 쓰지 않는다.
    async with factory.begin() as session:
        await session.execute(text("UPDATE ev_stations SET slow_available = 0"))
    await set_feed(factory, status_received_at=now_utc() + timedelta(seconds=1))
    again_on = bodies(client)
    switch(False)
    assert bodies(client) == again_on != replaced


async def test_a_kept_page_of_a_failed_round_is_visible_everywhere(client, factory, shared):
    """첫 쪽을 저장한 뒤 둘째 쪽이 실패해도 Valkey와 ETag가 옛 답을 주지 않는다."""
    _, _, switch = shared
    await ledger(factory, *scattered())
    switch(True)
    before = bodies(client)
    params = dict(KOREA, zoom=6)
    etag = client.get(MAP, params=params).headers["etag"]
    rows = [(f"S{i:04}", "01", "3", "20261225010000") for i in range(400)]
    # 둘째 쪽은 비어 온다. 전체 건수보다 덜 받았으니 끝난 것이 아니다.
    source = Source(*rows, size=400, total=700)
    received = (await feed(factory))["status_received_at"]
    assert await poll(factory, source) == "failed" and len(source.seen) == 2
    assert (await feed(factory))["status_received_at"] == received
    kept = bodies(client)
    again_ = client.get(MAP, params=params, headers={"If-None-Match": etag})
    switch(False)
    assert bodies(client) == kept != before
    assert again_.status_code == 200 and again_.json()["counts"] == client.get(MAP, params=params).json()["counts"]
    run, = await runs(factory)
    assert (run.outcome, run.calls, run.received, run.error) == ("failed", 2, 400, "IncompletePages") and run.changed > 0
    # 바뀐 것이 없는 회차는 성공이다.
    assert await again(factory, Source()) == "ok"
    run = (await runs(factory))[0]
    assert (run.outcome, run.calls, run.received, run.error) == ("ok", 1, 0, None)
    assert (await feed(factory))["status_received_at"] > received


async def test_a_future_stamp_does_not_freeze_the_charger(client, factory):
    """앞날의 시각은 상태 회차와 전량에서 모두 버린다. 몇 분의 시계 차이는 받는다."""
    await ledger(factory, station("A", 100), station("B", 100, status="3", at="20991231235959"))
    assert await poll(factory, Source(("A", "01", "3", "20991231235959"))) == "ok"
    assert client.get("/v1/transport/ev/stations/A").json()["item"]["available"] == 1
    soon = stamp(now_utc() + timedelta(minutes=2))
    assert await again(factory, Source(("A", "01", "3", soon), ("B", "01", "2", "20261225010000"))) == "ok"
    a, b = client.get("/v1/transport/ev/stations").json()["items"]
    assert (a["available"], a["chargers"][0]["updated"], b["available"]) == (0, soon, 1)


async def test_station_list_narrows_without_changing_the_answer(client, factory, monkeypatch):
    """지도용 표로 후보를 좁혀도 원장만 읽을 때와 답이 같다. 좁힌 때는 원장을 다 읽지 않는다."""
    await ledger(factory, *scattered(), station("Big", 50, lng=127.5, lat=37.5, name="Mixed 100% _역"))
    box = dict(min_longitude=127.2, min_latitude=37.2, max_longitude=127.6, max_latitude=37.6)
    edge = dict(min_longitude=127.5, min_latitude=37.5, max_longitude=127.5, max_latitude=37.5)
    asked = [box, edge, dict(box, limit=7, offset=5), dict(q="Mixed"), dict(q="mixed"), dict(q="100% _"), dict(q="S01"),
             dict(q="S01", **box), dict(q="없는 곳"), KOREA, dict(q="서울", limit=1000), {}]
    url = "/v1/transport/ev/stations"
    seen, sent = [], set()

    async def spy(session, query, box, term, real=ev_stations.narrow):
        seen.append((result := await real(session, query, box, term)) is not query)
        if box and not term:
            sent.add(str(result.compile(dialect=session.bind.dialect)))
        return result

    monkeypatch.setattr(ev_stations, "narrow", spy)
    narrowed = [client.get(url, params=params) for params in asked]
    assert {r.status_code for r in narrowed} == {200}
    assert seen == [True] * 11 + [False]
    assert len(sent) == 1  # 후보 수가 달라도 같은 문장이라야 연결에 준비된 문장이 쌓이지 않는다.
    monkeypatch.setattr(ev_stations, "NARROW", 100)
    wide = [client.get(url, params=params).json() for params in asked]
    assert seen[12:].count(False) > 1

    async def off(session, query, box, term):
        return query

    monkeypatch.setattr(ev_stations, "narrow", off)
    assert [r.json() for r in narrowed] == wide == [client.get(url, params=params).json() for params in asked]
    assert [len(page["items"]) for page in wide[1:6]] == [1, 7, 1, 0, 1]


async def test_station_list_reads_an_old_ledger(client, factory):
    """지도용 표를 채우기 전에 받은 원장만 있어도 찾는다."""
    async with factory.begin() as session:
        await publish(session, "ev", [station("A")], now_utc())
    assert client.get("/v1/transport/ev/stations", params=dict(q="충전소 A", **KOREA)).json()["items"][0]["station_id"] == "A"


async def test_valkey_failures_only_slow_the_answer(client, factory, shared, monkeypatch):
    memory, store, switch = shared
    await ledger(factory, *scattered())
    plain = bodies(client)
    switch(True)
    assert bodies(client) == plain
    kept = dict(memory.data)
    # 고친 값, 자리를 바꾼 값, 서명은 맞지만 읽을 수 없는 값
    keys = list(kept)
    memory.data = {key: value[:-1] + bytes([value[-1] ^ 1]) for key, value in kept.items()}
    assert bodies(client) == plain
    memory.data = dict(zip(keys, [*list(kept.values())[1:], kept[keys[0]]], strict=True))
    assert bodies(client) == plain
    memory.data = {key: store.seal(key, b"x") for key in keys}
    assert bodies(client) == plain
    # 가득 차 쓰기만 거절한다
    memory.data = {}
    run = memory.execute

    async def full():
        if any(command is None for command in memory.commands) or not memory.commands:
            raise ConnectionError("OOM command not allowed")
        return await run()

    monkeypatch.setattr(memory, "execute", full)
    monkeypatch.setattr(memory, "set", lambda *_a, **_k: memory.commands.append(None))
    assert bodies(client) == plain and not memory.data
    # 느림: 읽기 상한을 넘기면 5초 동안 묻지 않는다
    calls = []

    async def slow():
        calls.append(1)
        await asyncio.sleep(5)

    monkeypatch.setattr(memory, "execute", slow)
    store._retry_at = 0
    begun = time.perf_counter()
    assert client.get(MAP, params=dict(KOREA, zoom=6)).status_code == 200
    assert len(calls) == 1 and time.perf_counter() - begun < 2 and not store.available


async def test_valkey_never_serves_a_round_before_or_after_its_own(client, factory, shared):
    """옛 스냅샷으로 읽던 요청이 회차가 끝난 뒤에 저장해도 새 요청은 그 값을 보지 않는다."""
    _, store, switch = shared
    await ledger(factory, *scattered())
    box = dict(west=124.0, south=32.0, east=132.0, north=40.0)
    async with factory() as session:
        session.info["transport_store"] = store
        head, revision, received = await ev_map._head(session)
        assert await poll(factory, Source(*[(f"S{i:04}", "01", "3", "20261225010000") for i in range(700)])) == "ok"
        old = await ev_map.read_map(session, ev_map.Shared(), (head.generation, revision, received), box, 6, (), (127, 37))
    switch(True)
    found = client.get(MAP, params=dict(KOREA, zoom=6)).json()
    async with factory() as session:
        free = await session.scalar(text("SELECT sum(slow_available + fast_available + rapid_available) FROM ev_stations"))
    assert found["counts"]["available"] == free < old["counts"].available
    assert found["counts"]["stations"] == old["counts"].stations == 700


async def test_valkey_writes_are_bounded(client, factory, shared, monkeypatch):
    memory, _, switch = shared
    await ledger(factory, *scattered())
    monkeypatch.setattr(ev_map, "SHARED_WRITES", 5)
    switch(True)
    for i in range(20):
        assert client.get(SEARCH, params={"q": f"없는말{i}"}).status_code == 200
    assert len(memory.data) == 5


async def test_clusters_hold_still_while_the_map_moves(client, factory):
    await ledger(factory, *scattered(2000))
    found = []
    for step in range(5):
        box = dict(min_longitude=126.2 + step / 50, max_longitude=127.2 + step / 50, min_latitude=36.2, max_latitude=37.8)
        found.append({(c["longitude"], c["latitude"], c["count"]) for c in client.get(MAP, params=dict(box, zoom=9)).json()["clusters"]})
    # 한 줄의 칸이 들고 나는 것 말고는 같은 묶음이다.
    assert all(len(a & b) >= len(a) * 0.7 for a, b in zip(found, found[1:]))


async def test_map_etag_and_inputs(client, factory):
    url = dict(KOREA, zoom=7)
    empty = client.get(MAP, params=url)
    assert empty.status_code == 503 and empty.json()["code"] == "EXPORT_NO_HISTORY"
    async with factory.begin() as session:
        await publish(session, "ev", [station("A")], now_utc() - timedelta(days=1))
    # 이 기능을 켜기 전에 받은 원장만 있으면 지도는 아직 열리지 않는다.
    assert client.get(MAP, params=url).status_code == 503
    assert client.get("/v1/transport/ev/stations").status_code == 200
    await ledger(factory, station("A"))
    first = client.get(MAP, params=url)
    assert first.status_code == 200
    assert first.headers.get_list("cache-control") == ["private, no-store"]
    tag = {"If-None-Match": first.headers["etag"]}
    cached = client.get(MAP, params=url, headers=tag)
    assert cached.status_code == 304 and cached.content == b""
    assert cached.headers["etag"] == first.headers["etag"]
    assert cached.headers.get_list("cache-control") == ["private, no-store"]
    assert client.get(MAP, params=url).content == first.content
    assert await poll(factory, Source(("A", "01", "3", "20261225010000"))) == "ok"
    second = client.get(MAP, params=url, headers=tag)
    assert second.status_code == 200 and second.json()["counts"]["available"] == 0
    assert second.headers["etag"] != first.headers["etag"]
    assert second.headers.get_list("cache-control") == ["private, no-store"]
    for bad in (dict(zoom=3), dict(zoom=21), dict(speed="빠름"), dict(speed="slow,"), dict(min_longitude=133), dict(min_longitude="nan"),
                dict(center_longitude=127), dict(max_latitude=91)):
        assert client.get(MAP, params={**url, **bad}).status_code == 422, bad
    assert client.get(MAP, params=dict(zoom=7)).status_code == 422
    outside = dict(min_longitude=10, max_longitude=20, min_latitude=10, max_latitude=20, zoom=7)
    assert client.get(MAP, params=outside).json()["counts"]["stations"] == 0


async def test_search(client, factory):
    await ledger(factory, station("A", 7, name="강남 시청"), station("B", 100, name="시청 앞"), station("C", name="50%_할인"),
                 *[station(f"N{i:02}", name=f"공영 {i:02}") for i in range(21)])
    assert [i["station_id"] for i in client.get(SEARCH, params={"q": " 시청 "}).json()["items"]] == ["B", "A"]
    assert [i["station_id"] for i in client.get(SEARCH, params={"q": "시청", "speed": "slow"}).json()["items"]] == ["A"]
    assert [i["station_id"] for i in client.get(SEARCH, params={"q": "%_"}).json()["items"]] == ["C"]
    assert len(client.get(SEARCH, params={"q": "n0"}).json()["items"]) == 10
    many = client.get(SEARCH, params={"q": "공영"}).json()
    assert many["truncated"] and [i["name"] for i in many["items"]] == [f"공영 {i:02}" for i in range(20)]
    tag = client.get(SEARCH, params={"q": "공영"}).headers["etag"]
    assert client.get(SEARCH, params={"q": "공영"}, headers={"If-None-Match": tag}).status_code == 304
    for bad in ("시", " 시 ", "가\0나", "a" * 101):
        assert client.get(SEARCH, params={"q": bad}).status_code == 422


async def test_reads_stay_fast_with_the_whole_country(client, factory):
    """충전소 10만 곳, 충전기 53만 기. 색인을 못 쓰거나 표를 되풀이해 읽으면 넘는다."""
    await ledger(factory, station("A"))
    async with factory.begin() as session:
        await session.execute(text("""
            INSERT INTO ev_stations (station_id, name, address, longitude, latitude, max_kw, search_text,
                                     slow_total, fast_total, rapid_total, unknown_total, slow_available, rapid_available)
            SELECT 'X' || i, '충전소 ' || i, '경기 수원시 ' || i, 126 + random() * 3, 34.5 + random() * 3.5, 100,
                   '충전소 ' || i || E'\\n경기 수원시 ' || i || E'\\n한국 운영사\\nx' || i, 3, 0, 2, 0, 1, 1
            FROM generate_series(1, 100000) i"""))
        await session.execute(text("""
            INSERT INTO ev_charger_status SELECT 'X' || i, lpad(c::text, 2, '0'), 1, '2', '20261225000000'
            FROM generate_series(1, 100000) i, generate_series(1, 5) c"""))
    async with factory() as session:
        await session.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        await session.execute(text("VACUUM ANALYZE ev_stations, ev_charger_status"))
    slow = {}
    for name, path, params in (
        ("전국", MAP, dict(KOREA, zoom=8)),
        ("시도", MAP, dict(min_longitude=127, max_longitude=128, min_latitude=36.5, max_latitude=37.5, zoom=10, speed="rapid")),
        ("동네", MAP, dict(min_longitude=127, max_longitude=127.03, min_latitude=37, max_latitude=37.03, zoom=15)),
        ("검색", SEARCH, {"q": "수원"}),
        ("없는 검색", SEARCH, {"q": "없는말"}),
    ):
        spent = []
        for _ in range(3):
            begun = time.perf_counter()
            assert client.get(path, params=params).status_code == 200
            spent.append(time.perf_counter() - begun)
        slow[name] = round(min(spent) * 1000)
    print("조회 ms", slow)
    # 동네 범위는 색인으로 찾는다. 나머지는 표를 한 번 읽는 비용까지만 허용한다. CI 장비의 차이를 두고 잡는다.
    assert slow["동네"] < 100 and max(slow.values()) < 500, slow
    changes = [(f"X{i}", "01", "3", "20261225010000") for i in range(1, 9001)]
    begun = time.perf_counter()
    assert await poll(factory, Source(*changes)) == "ok"
    print("한 회차 ms", round((time.perf_counter() - begun) * 1000))
    assert (await runs(factory))[0].changed == 9000
