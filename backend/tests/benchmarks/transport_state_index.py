"""교통 상태 색인 준비의 SQL·대기·조립 시간과 교체 메모리를 합성 자료로 잰다.

이 스크립트가 표를 비우고 다시 채운다. 버리는 시험 DB(`KOR_TRAVEL_TRANSPORT_TEST_DATABASE=1`)에서만 실행한다.
    cd backend && PYTHONPATH=. TEST_DATABASE_URL=... KOR_TRAVEL_TRANSPORT_TEST_DATABASE=1 python tests/benchmarks/transport_state_index.py
행 수는 2026-12-22 운영 집계(주유소 11,924·유가 59,620·휴게소 430·먹거리 코드 588·메뉴 7,353)에 맞췄다.
"""

import asyncio
import os
import time
import tracemalloc
from datetime import timedelta

from sqlalchemy import event, insert, text, update

from app import service_exports as se
from app import transport_state as state
from app.core.time_utils import now_utc
from app.db.session import create_engine_and_session_factory
from app.models import (
    FuelLatestPrice,
    FuelStation,
    HighwayIncident,
    HighwayIncidentSnapshot,
    RestAreaCode,
    RestAreaFoodMenu,
    RestAreaFuelPrice,
    RestAreaReference,
    TransportCollectionState,
)
from app.services.rest_area_collection import rest_area_identity

STATIONS, REST, CODES, MENUS, INCIDENTS = 11_924, 430, 588, 7_353, 300
TABLES = (
    "fuel_latest_prices, fuel_stations, rest_area_references, rest_area_fuel_prices, rest_area_codes, "
    "rest_area_food_menus, rest_area_menu_picks, highway_incidents, highway_incident_snapshots, "
    "transport_collection_states"
)


async def seed(factory):
    now = now_utc() - timedelta(minutes=1)
    seen = dict(first_seen_at=now, last_seen_at=now)

    def area(i):
        return f"가상{i // 2}", f"가상{i % 30}선", "상행" if i % 2 else "하행"

    async with factory() as session:
        await session.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        rows = {
            TransportCollectionState: [
                dict(source=s, last_success_at=now, updated_at=now) for s in state.SOURCES.values() if s
            ],
            FuelStation: [
                dict(
                    source=se.OPINET_SOURCE, identity_key=f"A{i:07}", source_station_id=f"A{i:07}",
                    name=f"가상{i % 215}휴게소주유소" if i < 430 else f"가상 {i} 주유소", query_level="sigungu",
                    sido_value="01", sido_name="서울", sigungu_value="0101", sigungu_name="종로구", source_kinds=[],
                    longitude=126 + (i % 300) / 100, latitude=34 + (i % 400) / 100, **seen,
                )
                for i in range(STATIONS)
            ],
            FuelLatestPrice: [
                dict(fuel_station_id=i + 1, product_code=code, snapshot_id=1, price=1700, observed_at=now, collected_at=now)
                for i in range(STATIONS)
                for code in ("B027", "D047", "B034", "C004", "K015")
            ],
            RestAreaReference: [
                dict(
                    source=se.REST_AREA_SOURCE, identity_key=rest_area_identity(*area(i)), name=area(i)[0],
                    route_name=area(i)[1], direction=area(i)[2],
                    longitude=126 + (i % 300) / 100, latitude=34 + (i % 400) / 100, **seen,
                )
                for i in range(REST)
            ],
            RestAreaFuelPrice: [
                dict(
                    source=se.REST_AREA_FUEL_SOURCE, service_area_code=f"B{i:05}", service_area_code2=f"{i:06}",
                    service_area_name=area(i)[0] + "주유소", route_name=area(i)[1], direction=area(i)[2],
                    gasoline_price=1700, **seen,
                )
                for i in range(227)
            ],
            RestAreaCode: [
                dict(
                    source=se.REST_AREA_FOOD_SOURCE, std_rest_code=f"{i:06}", name=area(i)[0] + ("휴게소" if i < 430 else "주유소"),
                    facility_class="rest_area" if i < 430 else "gas_station", direction="up" if i % 2 else "down",
                    route_name=area(i)[1], **seen,
                )
                for i in range(CODES)
            ],
            RestAreaFoodMenu: [
                dict(
                    source=se.REST_AREA_FOOD_SOURCE, std_rest_code=f"{i % 430:06}", seq=str(i // 430),
                    food_name=f"가상 메뉴 {i}", price=8000 + i % 4000, is_best=i % 9 == 0, **seen,
                )
                for i in range(MENUS)
            ],
            HighwayIncidentSnapshot: [
                dict(
                    id=i + 1, source=se.INCIDENT_SOURCE, identity_key=f"k{i}", observed_at=now, collected_at=now,
                    occurred_date="2026.12.22", occurred_time=f"{i % 24:02}:{i % 60:02}:00", route_no=f"{i:04}",
                    incident_type="작업", incident_type_code="02", message=f"가상 {i}",
                    longitude=127 + i / 1000, latitude=36 + i / 1000,
                )
                for i in range(INCIDENTS)
            ],
            HighwayIncident: [
                dict(source=se.INCIDENT_SOURCE, identity_key=f"k{i}", latest_snapshot_id=i + 1, **seen)
                for i in range(INCIDENTS)
            ],
        }
        for model, values in rows.items():
            await session.execute(insert(model), values)
        await session.commit()


async def measure(factory, engine):
    sql = {"n": 0, "s": 0.0}

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def before(conn, *_):
        conn.info["t"] = time.perf_counter()

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def after(conn, *_):
        sql["n"] += 1
        sql["s"] += time.perf_counter() - conn.info["t"]

    async def lag(stop, seen):
        while not stop.is_set():
            started = time.perf_counter()
            await asyncio.sleep(0.005)
            seen.append(time.perf_counter() - started - 0.005)

    async def read(cache, k):
        async with factory() as session:
            await se._begin_snapshot(session)
            current = await cache.current(session)
            return await current.index(k)

    cache = state.Cache()
    for label in ("첫 준비", "다시 준비"):
        for k in (state.AIR, state.INCIDENTS, state.FUEL, state.REST):
            if label != "첫 준비":
                cache.entries.pop(k)
            sql.update(n=0, s=0.0)
            stop, lags = asyncio.Event(), []
            watcher = asyncio.create_task(lag(stop, lags))
            wall, cpu, loop = time.perf_counter(), time.process_time(), time.thread_time()
            index = await read(cache, k)
            wall, cpu, loop = time.perf_counter() - wall, time.process_time() - cpu, time.thread_time() - loop
            stop.set()
            await watcher
            print(
                f"{label} {k:18} 건수={len(index.keys):6} 전체={wall * 1000:7.0f}ms SQL={sql['s'] * 1000:6.0f}ms({sql['n']}) "
                f"CPU={cpu * 1000:6.0f}ms 이벤트루프CPU={loop * 1000:6.0f}ms 루프최대지연={max(lags, default=0) * 1000:5.0f}ms"
            )
    cache.entries.clear()
    started = time.perf_counter()

    async def one():
        begun = time.perf_counter()
        await read(cache, state.FUEL)
        return time.perf_counter() - begun

    waits = await asyncio.gather(*(one() for _ in range(5)))
    print(f"동시 5건 주유소 첫 조회: 전체={(time.perf_counter() - started) * 1000:.0f}ms 각각={[round(w * 1000) for w in waits]}")

    async def status(cache):
        begun = time.perf_counter()
        async with factory() as session:
            await se._begin_snapshot(session)
            result = await (await cache.current(session)).status()
        assert all(item["loaded"] for item in result["datasets"])
        return (time.perf_counter() - begun) * 1000

    cache = state.Cache()
    print(f"상태 6종, 색인 없음: {await status(cache):.0f}ms")
    cache = state.Cache()
    held, most = set(), 0

    @event.listens_for(engine.sync_engine, "checkout")
    def checkout(_connection, record, _proxy):
        nonlocal most
        held.add(record)
        most = max(most, len(held))

    event.listen(engine.sync_engine, "checkin", lambda _connection, record: held.discard(record))
    begun = time.perf_counter()
    warmer = asyncio.create_task(cache.keep_warm(factory))
    while len(cache.entries) < 4:
        await asyncio.sleep(0.01)
    print(f"미리 준비 4종: {(time.perf_counter() - begun) * 1000:.0f}ms 동시 연결 최대={most}")
    print(f"상태 6종, 미리 준비 뒤: {await status(cache):.0f}ms")
    async with factory() as session:
        await session.execute(update(FuelStation).where(FuelStation.id == 1).values(name="바뀐 이름"))
        await session.commit()
    print(f"상태 6종, 새 입력 직후: {await status(cache):.0f}ms")
    warmer.cancel()
    await asyncio.gather(warmer, return_exceptions=True)
    cache = state.Cache()
    tracemalloc.start()
    await read(cache, state.REST)
    one_generation = tracemalloc.get_traced_memory()[0]
    old = dict(cache.entries)
    cache.entries.clear()
    tracemalloc.reset_peak()
    await read(cache, state.REST)
    print(f"메모리: 한 세대={one_generation / 1e6:.1f}MB 교체 최대={tracemalloc.get_traced_memory()[1] / 1e6:.1f}MB ({len(old)}종)")


async def main():
    if os.getenv("KOR_TRAVEL_TRANSPORT_TEST_DATABASE") != "1":
        raise SystemExit("버리는 시험 DB에서만 실행하세요(KOR_TRAVEL_TRANSPORT_TEST_DATABASE=1).")
    engine, factory = create_engine_and_session_factory(os.environ["TEST_DATABASE_URL"])
    await seed(factory)
    await measure(factory, engine)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
