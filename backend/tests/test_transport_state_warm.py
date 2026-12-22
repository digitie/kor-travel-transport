"""교통 상태 색인을 미리 준비하는 규칙: 유효 시간 경계, 세대 순서, 실패·취소."""

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from test_service_exports import (
    HEADERS,
    LOOPBACK_CLIENT,
    OPINET_SOURCE,
    TOKEN,
    _run,
    _seed_fuel_station,
    _set_state,
)

from app import transport_state as state
from app.core.time_utils import now_utc
from app.db.session import create_engine_and_session_factory
from app.main import create_app
from app.transport_index import Index

T0 = datetime(2026, 12, 22, tzinfo=UTC)
FUEL, REST, AIR = state.FUEL, state.REST, state.AIR


class World:
    """시계와 원장 세대를 손으로 움직이고 조립 횟수를 센다."""

    def __init__(self, monkeypatch, dialect="sqlite"):
        self.now, self.generation, self.dialect, self.reads = 1000.0, 0, dialect, 0
        self.cache = state.Cache()
        self.builds, self.error, self.gate, self.started = [], None, None, asyncio.Event()
        monkeypatch.setattr(state, "monotonic", lambda: self.now)

        async def build(snapshot, k, stamp):
            self.builds.append((k, stamp))
            self.started.set()
            if self.gate:
                await self.gate.wait()
            if self.error:
                raise self.error
            return Index(k, stamp, [dict(feature_id=f"{k}-{stamp[0][1]}", coord=None)])

        monkeypatch.setattr(state.Snapshot, "build", build)

    def read(self):
        when = T0 + timedelta(hours=self.generation)
        times = {k: None if k == AIR else when for k in state.SOURCES}
        versions = {"places." + n: ("e", self.generation) for names in state.INPUTS.values() for n in names}
        session = SimpleNamespace(bind=SimpleNamespace(dialect=SimpleNamespace(name=self.dialect)))
        self.reads += 1
        return state.Snapshot(self.cache, session, times, versions, self.now, (self.reads,))


async def test_ttl_boundary_and_unchanged_inputs(monkeypatch):
    world = World(monkeypatch)
    first = await world.read().index(REST)
    world.now += 299
    assert await world.read().index(REST) is first
    world.now += 1
    second = await world.read().index(REST)
    assert second is not first and second.generation == first.generation and len(world.builds) == 2

    # 변경 번호가 그대로인 주유소는 다시 조립하지 않고 유효 시간만 잇는다. 번호가 바뀌면 다시 만든다.
    world = World(monkeypatch, "postgresql")
    first = await world.read().index(FUEL)
    world.now += 300
    assert await world.read().index(FUEL) is first and len(world.builds) == 1
    world.now += 299
    assert await world.read().index(FUEL) is first
    world.generation += 1
    assert await world.read().index(FUEL) is not first and len(world.builds) == 2


async def test_refresh_before_expiry_builds_once_without_blocking(monkeypatch):
    world = World(monkeypatch)
    first = await world.read().index(REST)
    world.now += 239
    assert not world.read().due(REST)
    world.now += 1
    assert world.read().due(REST)
    world.gate, world.started = asyncio.Event(), asyncio.Event()
    refreshes = [asyncio.create_task(world.read().index(REST, refresh=True)) for _ in range(3)]
    await world.started.wait()
    # 준비하는 동안에도 유효한 색인은 잠금을 기다리지 않는다.
    assert await asyncio.wait_for(world.read().index(REST), 1) is first
    world.gate.set()
    results = await asyncio.gather(*refreshes)
    assert len(world.builds) == 2 and len({id(x) for x in results}) == 1
    assert world.cache.entries[REST] is results[0] and not world.read().due(REST)


async def test_concurrent_first_requests_share_one_build(monkeypatch):
    world = World(monkeypatch)
    results = await asyncio.gather(*(world.read().index(FUEL) for _ in range(8)))
    assert len(world.builds) == 1 and len({id(x) for x in results}) == 1


async def test_slow_old_snapshot_never_replaces_a_newer_generation(monkeypatch):
    world = World(monkeypatch)
    world.gate = asyncio.Event()
    old = world.read()
    late = world.read()  # 같은 옛 스냅샷을 쥔 채 잠금 뒤에서 기다리는 요청
    building = asyncio.create_task(old.index(FUEL))
    await world.started.wait()
    world.now += 1
    world.generation += 1
    newer = asyncio.create_task(world.read().index(FUEL))
    await asyncio.sleep(0)
    waiting = asyncio.create_task(late.index(FUEL))
    await asyncio.sleep(0)
    world.gate.set()
    first, second, third = await asyncio.gather(building, newer, waiting)
    assert first.stamp != second.stamp and third is second
    assert world.cache.entries[FUEL] is second and len(world.builds) == 2
    # 게시된 뒤에 온 옛 스냅샷도 새 세대를 그대로 쓴다.
    assert await old.index(FUEL) is second and len(world.builds) == 2


async def test_database_order_decides_even_when_clocks_disagree(monkeypatch):
    world = World(monkeypatch)
    old = world.read()
    world.generation += 1
    new = world.read()
    # 옛 스냅샷이 세대를 늦게 읽어 시계로는 더 새것처럼 보인다.
    old.begun, new.begun = world.now + 10, world.now
    newest = await new.index(FUEL)
    assert await old.index(FUEL) is newest and len(world.builds) == 1
    # 만료가 가까워 다시 준비할 때도 옛 스냅샷은 새 세대를 덮지 않는다.
    world.now += 250
    assert await old.index(FUEL, refresh=True) is newest and world.cache.entries[FUEL] is newest
    assert len(world.builds) == 1


async def test_postgresql_snapshots_are_ordered_by_what_they_see(test_settings):
    if not test_settings.database_url.startswith("postgresql"):
        pytest.skip("스냅샷 순서는 PostgreSQL이 정한다")
    engine, factory = create_engine_and_session_factory(test_settings.database_url)

    async def commit(session):
        await _set_state(session, OPINET_SOURCE, last_success_at=now_utc())
        await session.commit()

    async with factory() as writer, factory() as open_writer:
        async with state.read_snapshot(factory) as before:
            await commit(writer)
            async with state.read_snapshot(factory) as after, state.read_snapshot(factory) as same:
                # 읽는 순서를 뒤집어도 잡은 순서대로다. transaction 번호는 클러스터가 함께 써서, 다른 데이터베이스에
                # 쓰기가 있으면 나중에 잡은 쪽이 더 클 수 있다. 같은 스냅샷은 다시 읽어도 같다.
                late, twin, early, again = [await state.snapshot_order(s) for s in (after, same, before, after)]
                assert early < late <= twin
                assert again == late
        # 먼저 시작한 transaction이 나중에 끝나도 끝나기 전의 스냅샷이 더 옛것이다.
        await open_writer.execute(text("SELECT pg_current_xact_id()"))
        await commit(writer)
        async with state.read_snapshot(factory) as before:
            await open_writer.commit()
            async with state.read_snapshot(factory) as after:
                assert await state.snapshot_order(before) < await state.snapshot_order(after)
    await engine.dispose()


async def test_values_and_collection_time_come_from_the_same_snapshot(monkeypatch):
    from app import transport_records as records

    async def hydrate(session, items):
        return [dict(item, prices=[session.generation]) for item in items]

    monkeypatch.setattr(records, "hydrate", hydrate)
    monkeypatch.setattr(state, "now_utc", lambda: T0 + timedelta(hours=1))
    world = World(monkeypatch)

    def read():
        snapshot = world.read()
        snapshot.session.generation = world.generation
        return snapshot

    old = read()
    world.generation += 1
    new = read()
    index = await new.index(FUEL)
    # 새 색인을 쓰더라도 옛 스냅샷에서 읽은 가격에는 그 스냅샷의 수집 시각을 붙인다.
    for snapshot, generation in ((old, 0), (new, 1)):
        page, _ = await snapshot.page(FUEL, (10, None, None))
        detail = await snapshot.detail(FUEL, index.keys[0], history=True)
        for item, fresh in ((page["items"][0], page["freshness"]), (detail["item"], detail["freshness"])):
            assert item["prices"] == [generation]
            assert fresh["source_collected_at"] == T0 + timedelta(hours=generation)
            assert fresh["age_seconds"] == 3600 * (1 - generation)
    # 상태는 색인에서만 읽으므로 색인의 시각이다.
    status = {row["dataset"]: row for row in (await old.status())["datasets"]}
    assert status["transport." + FUEL]["freshness"]["source_collected_at"] == T0 + timedelta(hours=1)


@pytest.mark.parametrize("stuck", ["open", "read", "close"])
async def test_stuck_connection_is_logged_and_preparation_resumes(monkeypatch, caplog, stuck):
    world = World(monkeypatch)
    hang, invalidated, stuck_once = asyncio.Event(), [], [stuck]

    async def step(name):
        if stuck_once == [name]:
            stuck_once.clear()
            await hang.wait()

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def invalidate(self):
            invalidated.append(1)

    async def current(_cache, _session):
        await step("read")
        return world.read()

    monkeypatch.setattr(state.se, "_begin_snapshot", lambda _session: step("open"))
    monkeypatch.setattr(state.se, "_end_snapshot", lambda _session: step("close"))
    monkeypatch.setattr(state.Cache, "current", current)
    for name, value in (("CHECK_TIMEOUT", 0.05), ("CLOSE_TIMEOUT", 0.05), ("POLL_SECONDS", 0)):
        monkeypatch.setattr(state, name, value)
    task = asyncio.create_task(world.cache.keep_warm(Session))
    async with asyncio.timeout(5):
        while len(world.cache.entries) < 4:
            await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ("닫지 못해" in caplog.text and invalidated == [1]) if stuck == "close" else "TimeoutError" in caplog.text


async def test_previous_generation_is_labelled_and_never_hides_failure_or_expiry(monkeypatch):
    world = World(monkeypatch)
    first = await world.read().index(FUEL)
    world.generation += 1
    world.cache.warming = True
    current = world.read()
    served = await current.index(FUEL)
    fresh = current.freshness(FUEL, served)
    assert served is first and fresh["source_collected_at"] == T0 and fresh["generation"] == first.generation
    # 휴게소를 조립할 때는 같은 스냅샷의 주유소만 쓴다.
    assert await current.index(FUEL, exact=True) is not first

    world.generation += 1
    world.error = ValueError("원천 오류")
    with pytest.raises(ValueError):
        await world.read().index(FUEL, refresh=True)
    with pytest.raises(ValueError):
        await world.read().index(FUEL)
    world.error = None
    assert (await world.read().index(FUEL)).stamp == world.read().stamp(FUEL)

    world.generation += 1
    world.now += 300
    builds = len(world.builds)
    assert (await world.read().index(FUEL)).stamp == world.read().stamp(FUEL)
    assert len(world.builds) == builds + 1

    # 미리 준비가 돌지 않으면 예전처럼 요청이 새 세대를 바로 만든다.
    world.cache.warming = False
    world.generation += 1
    assert (await world.read().index(FUEL)).stamp == world.read().stamp(FUEL)


async def test_station_newer_than_the_request_snapshot_is_skipped(monkeypatch):
    from app import transport_records as records

    class EmptySession:
        async def execute(self, _statement):
            return []

    async def no_rows(_session, _statement):
        return []

    monkeypatch.setattr(records, "fuel_rows", no_rows)
    assert await records.hydrate(EmptySession(), [{"_id": 7, "feature_id": "new"}]) == []


async def test_changed_inputs_settle_and_failures_back_off(monkeypatch):
    world = World(monkeypatch)
    assert world.read().due(FUEL)
    await world.read().index(FUEL)
    world.generation += 1
    world.now += 29
    assert not world.read().due(FUEL)
    world.now += 1
    assert world.read().due(FUEL)
    world.cache.retry_at[FUEL] = world.now + 30
    assert not world.read().due(FUEL)
    world.now += 30
    assert world.read().due(FUEL)
    empty = world.read()
    empty.times[FUEL] = None
    assert not empty.due(FUEL)
    with pytest.raises(state.Missing):
        await empty.index(FUEL)


async def test_keep_warm_survives_failures_and_cancels_cleanly(monkeypatch, caplog):
    world = World(monkeypatch)
    opened, broken = [], [OperationalError("SELECT 1", {}, OSError("비밀 주소"))]

    @asynccontextmanager
    async def snapshots(_factory):
        opened.append(1)
        if broken:
            raise broken.pop()
        yield object()

    async def current(_cache, _session):
        return world.read()

    monkeypatch.setattr(state, "read_snapshot", snapshots)
    monkeypatch.setattr(state.Cache, "current", current)
    monkeypatch.setattr(state, "POLL_SECONDS", 0)
    task = asyncio.create_task(world.cache.keep_warm(None))
    while len(world.cache.entries) < 4:
        await asyncio.sleep(0)
    assert [k for k, _ in world.builds] == [AIR, state.INCIDENTS, FUEL, REST] and world.cache.warming

    world.error, world.generation = KeyError("비밀 본문"), 1
    world.now += 30
    while FUEL not in world.cache.retry_at:
        await asyncio.sleep(0)
    assert "비밀" not in caplog.text and "KeyError" in caplog.text and "OperationalError" in caplog.text

    before = dict(world.cache.entries)
    world.error, world.gate, world.started = None, asyncio.Event(), asyncio.Event()
    world.now += 30
    await world.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not world.cache.warming and world.cache.entries == before
    assert not any(lock.locked() for lock in world.cache.locks.values())


async def test_restored_database_does_not_spin_or_block_other_kinds(monkeypatch):
    """DB를 복원해 스냅샷 순서가 작아지면 색인은 만료 뒤에 새로 만든다. 그때까지 쉬지 않고 돌지 않는다."""
    world, refreshed, naps = World(monkeypatch), [], []

    @asynccontextmanager
    async def snapshots(_factory):
        yield object()

    async def current(_cache, _session):
        return world.read()

    async def nap(seconds):
        naps.append(world.now)
        world.now += seconds
        if world.now >= 1310:
            raise asyncio.CancelledError

    real = state.Cache.refresh

    async def refresh(cache, factory):
        assert len(refreshed) < 60, "쉬지 않고 돈다"
        refreshed.append((world.now, k := await real(cache, factory)))
        return k

    monkeypatch.setattr(state, "read_snapshot", snapshots)
    monkeypatch.setattr(state.Cache, "current", current)
    monkeypatch.setattr(state.Cache, "refresh", refresh)
    world.reads = 1000
    for k in world.cache.locks:
        await world.read().index(k)
    world.reads, before = 0, dict(world.cache.entries)  # 복원: 순서 번호가 처음부터 다시 는다.
    world.now += 239
    monkeypatch.setattr(state, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": nap}))
    with pytest.raises(asyncio.CancelledError):
        await world.cache.keep_warm(None)
    kinds = list(world.cache.locks)
    # 종류마다 240초, 270초에 한 번씩만 해 보고, 만료된 300초 뒤에 새로 만든다.
    tried = [k for now, k in refreshed if k and now < 1299]
    assert tried == kinds * 2 and naps
    assert all(world.cache.entries[k] is not before[k] and world.cache.entries[k].order < (1000,) for k in kinds)


def test_running_api_prepares_before_the_first_read(test_settings):
    if not test_settings.database_url.startswith("postgresql"):
        pytest.skip("미리 준비는 PostgreSQL API에서만 돈다")
    test_settings.transport_service_export_token = TOKEN
    test_settings.trusted_hosts_csv = "testserver,127.0.0.1"
    seen = now_utc() - timedelta(minutes=2)

    async def seed(session):
        await _seed_fuel_station(session, seen_at=seen)
        await _set_state(session, OPINET_SOURCE, last_success_at=seen)

    app = create_app(test_settings)
    with TestClient(app, client=LOOPBACK_CLIENT) as client:
        _run(client, seed)
    test_settings.transport_state_warm_enabled = True
    app = create_app(test_settings)
    with TestClient(app, client=LOOPBACK_CLIENT) as client:
        cache = client.app.state.transport_index
        deadline = time.monotonic() + 20
        while FUEL not in cache.entries and time.monotonic() < deadline:
            time.sleep(0.05)
        prepared = cache.entries[FUEL]
        body = client.get("/v1/service/transport/fuel-stations", headers=HEADERS).json()["data"]
        assert body["freshness"]["generation"] == prepared.generation and len(body["items"]) == 1
        assert cache.warming
    assert not cache.warming
