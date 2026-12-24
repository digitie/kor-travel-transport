"""충전기 상태 받기와 지도 조회. 외부 연결 없이 합성 응답으로 본다."""

import asyncio
import logging
import random
import time
from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import text

from app.core.time_utils import SEOUL_TZ, now_utc
from app.mobility import publish
from app.services import ev_status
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


async def ledger(factory, *items, at=None, tail=None):
    at = at or now_utc()
    async with factory.begin() as session:
        await publish(session, "ev", list(items), at)
        await ev_status.publish_stations(session, list(items), at, tail)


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
    await ledger(factory, station("A", 100, 50, at="20261225010000"), station("C", 7), at=full, tail=tail)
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


async def test_long_full_does_not_claim_the_tail(factory):
    at = now_utc()
    await ledger(factory, station("A"), at=at, tail=at + timedelta(minutes=9, seconds=1))
    assert (await feed(factory))["status_received_at"] == at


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
                assert sum(c["count"] for c in found["clusters"]) == len(expected)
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
    assert not found["items"] and found["clusters"] and len(found["nearest"]) == 20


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
    assert first.headers["cache-control"] == "public, max-age=60"
    tag = {"If-None-Match": first.headers["etag"]}
    assert client.get(MAP, params=url, headers=tag).status_code == 304
    assert client.get(MAP, params=url).content == first.content
    assert await poll(factory, Source(("A", "01", "3", "20261225010000"))) == "ok"
    second = client.get(MAP, params=url, headers=tag)
    assert second.status_code == 200 and second.json()["counts"]["available"] == 0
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
