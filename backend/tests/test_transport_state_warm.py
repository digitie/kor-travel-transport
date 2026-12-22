"""교통 상태 색인을 미리 준비하는 규칙: 유효 시간 경계, 세대 순서, 실패·취소."""

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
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
from app.main import create_app
from app.transport_index import Index

T0 = datetime(2026, 12, 22, tzinfo=UTC)
FUEL, REST, AIR = state.FUEL, state.REST, state.AIR


class World:
    """시계와 원장 세대를 손으로 움직이고 조립 횟수를 센다."""

    def __init__(self, monkeypatch, dialect="sqlite"):
        self.now, self.generation, self.dialect = 1000.0, 0, dialect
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
        return state.Snapshot(self.cache, session, times, versions, self.now)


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
