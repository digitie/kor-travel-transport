"""세대별 내부 조회. 같은 RR 스냅샷에서 색인 입력과 선택된 상세를 읽는다.

색인은 SQL보다 조립 CPU가 길다(운영 상태 조회 4~25초). `keep_warm`이 시작 직후, 새 수집 뒤, 만료 전에 미리 준비한다.
규칙과 측정은 docs/architecture/transport-valkey.md의 "색인 미리 준비"를 따른다.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from time import monotonic

from sqlalchemy import func, select
from sqlalchemy.types import Text

from app import service_exports as se
from app import transport_records as records
from app.core.time_utils import now_utc, serialize_utc
from app.models import ReferenceExportInputRevision as Revision
from app.transport_index import Index
from app.transport_rest import build_rest

FUEL, REST, PRICES, FOOD, INCIDENTS, AIR = (
    "fuel_stations",
    "rest_areas",
    "rest_area_fuel_prices",
    "rest_area_food",
    "highway_incidents",
    "airports",
)
SOURCES = {
    FUEL: se.OPINET_SOURCE,
    REST: se.REST_AREA_SOURCE,
    PRICES: se.REST_AREA_FUEL_SOURCE,
    FOOD: se.REST_AREA_FOOD_SOURCE,
    INCIDENTS: se.INCIDENT_SOURCE,
    AIR: None,
}
MAX_AGE = {FUEL: 172800, REST: 691200, PRICES: 172800, FOOD: 691200, INCIDENTS: 1800, AIR: 691200}
INPUTS = {
    FUEL: ("fuel_stations", "fuel_latest_prices"),
    INCIDENTS: ("highway_incidents", "highway_incident_snapshots"),
    REST: (
        "rest_area_references",
        # 유가·메뉴에는 places 트리거가 없어 각 수집 성공 시각으로 구분한다.
    ),
}
MAX_ROWS = 30000
#: 색인 유효 시간(초). 입력을 읽은 스냅샷의 시작부터 센다.
TTL = 300
#: 만료 전 미리 준비를 시작하는 나이(초).
REFRESH_AGE = 240
#: 입력이 바뀌어도 이보다 젊은 색인은 미리 다시 만들지 않는다(초). 수집이 나눠 쓰는 동안 조립을 되풀이하지 않는다.
SETTLE_AGE = 30
#: 준비할 색인이 없을 때 입력 변경을 다시 보는 간격(초).
POLL_SECONDS = 5
#: 준비에 실패한 종류를 다시 시도하기까지(초).
RETRY_SECONDS = 30
#: 색인 하나를 미리 준비하는 상한(초).
BUILD_TIMEOUT = 120
#: 준비할 색인이 있는지 보는 상한(초). 연결을 얻어 세대를 읽는 데까지다.
CHECK_TIMEOUT = 15
#: 스냅샷을 닫는 상한(초). 멈춘 연결의 rollback을 끝없이 기다리지 않고 버린다.
CLOSE_TIMEOUT = 5

logger = logging.getLogger(__name__)


@asynccontextmanager
async def read_snapshot(session_factory):
    async with session_factory() as session:
        await se._begin_snapshot(session)
        try:
            yield session
        finally:
            try:
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await se._end_snapshot(session)
            except TimeoutError:
                logger.warning("교통 색인 스냅샷을 닫지 못해 연결을 버립니다")
                await session.invalidate()


async def snapshot_order(session):
    """이 스냅샷의 순서. DB가 정하므로 요청이 언제 시계를 읽었는지와 무관하다.

    뒤에 잡은 스냅샷은 xmax와 xmin이 작아지지 않고, 둘이 같으면 진행 중이던 transaction이 줄기만 한다. 셋이 모두 같으면 보이는
    내용도 같다.
    """
    if session.bind.dialect.name != "postgresql":
        return (monotonic(),)
    xmin, xmax, active = (await session.scalar(select(func.pg_current_snapshot().cast(Text)))).split(":")
    return int(xmax), int(xmin), -len([xid for xid in active.split(",") if xid])


class Missing(Exception):
    """최초 성공 전."""


class Cache:
    def __init__(self):
        self.entries = {}
        # 미리 준비하는 순서다. 가벼운 것부터 만들고, 휴게소는 주유소 색인을 쓴다.
        self.locks = {k: asyncio.Lock() for k in (AIR, INCIDENTS, FUEL, REST)}
        self.warming = False
        self.failed = {}
        self.retry_at = {}

    async def current(self, session):
        begun = monotonic()
        state = se.TransportCollectionState
        times = {
            source: serialize_utc(t)
            for source, t in await session.execute(
                select(state.source, state.last_success_at).where(
                    state.source.in_(list(SOURCES.values())), state.last_success_at.is_not(None)
                )
            )
        }
        versions = {
            name: (epoch, revision)
            for name, epoch, revision in await session.execute(
                select(Revision.component, Revision.epoch, Revision.revision).where(
                    Revision.component.like("places.%")
                )
            )
        }
        order = await snapshot_order(session)
        return Snapshot(self, session, {k: times.get(v) for k, v in SOURCES.items()}, versions, begun, order)

    async def refresh(self, session_factory):
        """준비할 때가 된 색인 하나를 만들고 종류를 돌려준다. 없으면 None. 실패했거나 나아지지 않은 종류는 잠시 쉰다."""
        async with asyncio.timeout(CHECK_TIMEOUT) as checking, read_snapshot(session_factory) as session:
            current = await self.current(session)
            k = next((k for k in self.locks if current.due(k)), None)
            checking.reschedule(None)  # 여기부터는 준비와 닫기의 상한이 따로 있다.
            if k is None:
                return None
            try:
                async with asyncio.timeout(BUILD_TIMEOUT):
                    await current.index(k, refresh=True)
            except Exception as exc:  # noqa: BLE001 - 한 종류의 실패가 다른 색인 준비를 막지 않는다.
                self.failed[k] = current.stamp(k)
                self.retry_at[k] = monotonic() + RETRY_SECONDS
                logger.warning("교통 색인 준비 실패 %s %s", k, type(exc).__name__)
            else:
                if current.due(k):
                    # 저장된 색인이 이 스냅샷보다 새로워 그대로 남았다(DB를 복원하면 순서 번호가 작아진다). 이 색인은 만료 뒤 새로
                    # 만들어지므로, 그때까지 쉬지 않고 되풀이하거나 다른 색인을 막지 않게 한다.
                    self.retry_at[k] = monotonic() + RETRY_SECONDS
            return k

    async def keep_warm(self, session_factory):
        """취소될 때까지 색인을 미리 준비한다. 도는 동안에만 새 세대를 기다리는 요청에 직전 세대를 준다."""
        self.warming = True
        try:
            while True:
                try:
                    if await self.refresh(session_factory):
                        continue
                except Exception as exc:  # noqa: BLE001 - DB가 돌아오면 이어서 준비한다.
                    logger.warning("교통 색인 확인 실패 %s", type(exc).__name__)
                await asyncio.sleep(POLL_SECONDS)
        finally:
            self.warming = False


class Snapshot:
    def __init__(self, cache, session, times, versions, begun, order):
        self.cache, self.session, self.times, self.versions = cache, session, times, versions
        #: 이 스냅샷을 읽기 시작한 시각. 유효 시간만 이 값으로 잰다.
        self.begun = begun
        #: 어느 스냅샷이 더 새로운지는 DB가 정한 순서로 가른다.
        self.order = order

    def stamp(self, k):
        deps = (REST, PRICES, FOOD, FUEL) if k == REST else (k,)
        return tuple(
            (
                name,
                self.times[name],
                tuple(self.versions.get("places." + col) for col in INPUTS.get(name, ())),
            )
            for name in deps
        )

    def due(self, k):
        """미리 준비할 때인가. 만료가 가깝거나, 입력이 바뀌고 직전 준비에서 조금 지났을 때다."""
        if (k != AIR and self.times[k] is None) or monotonic() < self.cache.retry_at.get(k, 0):
            return False
        entry = self.cache.entries.get(k)
        if entry is None:
            return True
        return monotonic() - entry.begun >= (REFRESH_AGE if entry.stamp == self.stamp(k) else SETTLE_AGE)

    def usable(self, k, stamp, exact):
        entry = self.cache.entries.get(k)
        if entry is None or monotonic() - entry.begun >= TTL:
            return None
        # 나보다 늦은 스냅샷에서 만든 색인은 내 입력보다 새롭다. 옛 입력으로 다시 만들어 덮어쓰지 않는다.
        if entry.stamp == stamp or entry.order > self.order:
            return entry
        # 새 세대는 뒤에서 준비 중이다. 유효 시간이 남은 직전 세대를 그 세대의 수집 시각과 함께 준다.
        # 새 세대 준비가 실패했으면 직전 세대로 가리지 않고 요청이 직접 만들어 오류를 드러낸다.
        if not exact and self.cache.warming and self.cache.failed.get(k) != stamp:
            return entry
        return None

    def unchanged(self, k, entry, stamp):
        """입력 표마다 변경 번호가 있는 종류만 같은 번호를 같은 내용으로 본다(번호는 PostgreSQL trigger가 올린다)."""
        return (
            entry is not None
            and entry.stamp == stamp
            and k in (FUEL, INCIDENTS)
            and self.session.bind.dialect.name == "postgresql"
            and all("places." + name in self.versions for name in INPUTS[k])
        )

    async def index(self, k, *, exact=False, refresh=False):
        """`exact`는 직전 세대를 받지 않는다. `refresh`는 만료가 가까운 색인도 새로 준비한다."""
        if k != AIR and self.times[k] is None:
            raise Missing
        stamp = self.stamp(k)
        if not refresh and (entry := self.usable(k, stamp, exact)):
            return entry
        async with self.cache.locks[k]:
            # 기다리는 동안 다른 요청이나 미리 준비가 끝냈을 수 있다.
            entry = self.usable(k, stamp, exact or refresh)
            if entry and (not refresh or entry.order > self.order or monotonic() - entry.begun < REFRESH_AGE):
                return entry
            entry = self.cache.entries.get(k)
            if self.unchanged(k, entry, stamp):
                entry.begun, entry.order = max(entry.begun, self.begun), max(entry.order, self.order)
                return entry
            try:
                entry = await self.build(k, stamp)
                if not entry.keys or len(entry.keys) > MAX_ROWS:
                    raise ValueError("교통 색인 크기 오류")
            except Exception:
                self.cache.failed[k] = stamp
                raise
            entry.begun, entry.order = self.begun, self.order
            self.cache.entries[k] = entry
            self.cache.failed.pop(k, None)
            return entry

    async def build(self, k, stamp):
        if k == AIR:
            return await asyncio.to_thread(
                lambda: Index(k, stamp, map(records.airport, se._airport_page(set()).items))
            )
        if k == REST:
            stations = (await self.index(FUEL, exact=True)).by_id.values() if self.times[FUEL] else ()
            result = await build_rest(self.session, list(stations))
            return await asyncio.to_thread(Index, k, stamp, result.pop("items"), result)
        if k == FUEL:
            s = se.FuelStation
            stmt = (
                select(s.id, s.source_station_id, s.name, s.longitude, s.latitude)
                .where(
                    s.source == se.OPINET_SOURCE,
                    s.source_station_id.is_not(None),
                    s.last_seen_at >= self.times[k] - se.CURRENT_SET_WINDOW,
                )
                .order_by(s.id)
            )
        else:
            stmt = (
                se.current_incidents(se._INCIDENT_COLUMN_NAMES, since=self.times[k])
                .where(se.HighwayIncident.source == se.INCIDENT_SOURCE)
                .order_by(se.HighwayIncidentSnapshot.id)
            )
        rows = (await self.session.execute(stmt.limit(MAX_ROWS + 1))).all()
        if len(rows) > MAX_ROWS:
            raise ValueError("교통 색인 상한 초과")
        items = map(records.station, rows) if k == FUEL else records.incidents(rows)
        return await asyncio.to_thread(Index, k, stamp, items)

    def freshness(self, k, index, *, hydrated=False):
        """색인의 수집 시각. `hydrated`는 값을 이 요청의 스냅샷에서 다시 읽은 응답이라 그 스냅샷의 수집 시각을 쓴다."""
        source = self.times[k] if hydrated else next((time for name, time, _ in index.stamp if name == k), None)
        if k != AIR and source is None:
            return None
        age = max(0, int((now_utc() - (source or index.loaded)).total_seconds()))
        count = len(index.keys)
        if k == PRICES:
            count = index.extra["price_count"]
        if k == FOOD:
            count = len(index.extra["food"])
        return dict(
            dataset="transport." + k,
            generation=index.generation,
            source_collected_at=source,
            loaded_at=index.loaded,
            age_seconds=age,
            max_age_seconds=MAX_AGE[k],
            stale=age > MAX_AGE[k],
            item_count=count,
            join=index.extra["join"] if k == PRICES else None,
        )

    async def status(self):
        result = []
        for k in SOURCES:
            fresh = error = None
            try:
                index = await self.index(REST if k in (PRICES, FOOD) else k)
                fresh = self.freshness(k, index)
            except Missing:
                pass
            except (ValueError, KeyError, TypeError):
                error = "TRANSPORT_STATE_UNAVAILABLE"
            result.append(
                dict(dataset="transport." + k, loaded=fresh is not None, freshness=fresh, error=error)
            )
        return dict(store="ok", datasets=result)

    async def page(self, k, selection):
        index = await self.index(k)
        selected, truncated, cursor = index.listing(selection)
        items = [dict(index.by_id[key], distance_m=d) for key, d in selected]
        if k == FUEL:
            items = await records.hydrate(self.session, items)
        data = dict(items=items, truncated=truncated, freshness=self.freshness(k, index, hydrated=k == FUEL))
        if k == REST:
            data["fuel_price_freshness"] = self.freshness(PRICES, index)
        return data, cursor

    async def detail(self, k, key, *, history=False):
        index = await self.index(k)
        current = index.extra.get("aliases", {}).get(key, key)
        if current not in index.by_id:
            return None
        item = dict(index.by_id[current], feature_id=key)
        if k == FUEL:
            item = next(iter(await records.hydrate(self.session, [item])), None)
            if item is None:
                return None
        data = dict(item=item, freshness=self.freshness(k, index, hydrated=k == FUEL))
        if k == REST:
            food = index.extra["food"].get(current)
            if food is not None and current != key:
                # 저장한 옛 ID와 메뉴 소속을 맞추되 정본과 짝 주유소의 데이터는 보존한다.
                food = dict(food, feature_id=key)
            data.update(
                fuel_price_freshness=self.freshness(PRICES, index),
                food=food,
                food_freshness=self.freshness(FOOD, index),
            )
        elif k == FUEL and not history and self.times[FOOD] and self.times[REST]:
            # 선택 정보의 형식 불일치가 주유소 본체를 막아서는 안 된다.
            try:
                rest = await self.index(REST)
            except (Missing, ValueError, KeyError, TypeError):
                return data
            data.update(
                rest_area_food=rest.extra["paired"].get(key), food_freshness=self.freshness(FOOD, rest)
            )
        return data
