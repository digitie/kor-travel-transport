"""통합 교통 통계(`GET /v1/transport/statistics`)의 집계.

응답 계약(경로·질의·모양·값의 의미)은 그대로이고, 운영 PostgreSQL에서 한 번의 캐시 미적중이 읽는 양을
조회 기간(`days`)에 비례하지 않게 바꾼다(2026-12-03 odroid 공개 GET: `days=1` 12.7초, 노선 필터로 교통·돌발을
비운 `days=1` 4.9초·`days=2` 20초 504 — 유가 집계가 기간이 늘면 계획이 무너진다).

- **유가**: `collected_at`은 수집 실행마다 한 값이고(한 실행의 행은 모두 같은 시각) 유가 원본은 오피넷 저장 한
  곳에서만, 성공 상태(`transport_collection_states`)와 같은 transaction에서 바뀐다. 그래서 "세대"(그 상태 행 +
  원본 최대 id)가 같으면 수집 시각별 부분 집계는 변하지 않는다. 세대 안에서 수집 시각마다 부분 집계(건수·합·
  최소·최대·최신 관측)를 한 번만 만들고, 주유소 수(`count(DISTINCT)`)는 유종·주유소별 마지막 수집 시각으로
  센다(마지막 수집 시각 >= cutoff ⇔ 창 안에 가격 행이 있다). 결과는 옛 단일 문장과 같다. 부분 집계 문장은
  수집 시각 등호(최대 3개)만 써서 기간이 길어도 `ix_fuel_prices_statistics_priced` 범위 탐색에 머문다(옛 문장은
  기간이 늘면 수 GB 표 전체 순차 스캔 + `count(DISTINCT)` 외부 정렬로 바뀌었다).
- **교통(5분 사전 집계)·돌발**: 안정 지연(`SEGMENT_STABLE_LAG`, 5분 통계 재대조 창 2시간 + 여유)보다 오래된
  UTC 정시·자정 구간의 부분 집계를 프로세스 안에 `SEGMENT_TTL_SECONDS` 동안 둔다. 요청은 첫 부분 시간과 최근
  몇 시간만 직접 읽는다. 오래된 bucket을 고치는 경로(지연 관측의 bucket 재계산, 7일 지평 repair)는 드물고
  그 반영 지연은 TTL로 묶인다(응답 자체도 이미 60초 캐시다).

SQLite(단위 시험)는 `date_bin`·`array_agg`가 없어 옛 단일 문장을 그대로 쓴다.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace
from typing import Any

from sqlalchemy import and_, func, literal_column, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    FuelPriceSnapshot,
    HighwayIncidentSnapshot,
    HighwayTrafficFiveMinuteStatistic,
    HighwayTrafficSnapshot,
    TransportCollectionState,
)
from app.services.transport_collection import OPINET_SOURCE

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
FIVE_MINUTES = timedelta(minutes=5)
SEGMENT_ORIGIN = datetime(2000, 1, 1, tzinfo=UTC)
#: 이 시각보다 오래된 정시 구간만 캐시한다. 5분 통계 재대조 창(`TRAFFIC_STATISTICS_RECENT_WINDOW` 2시간)과
#: 수집 transaction의 commit 지연을 넘는다. 돌발 관측 시각은 저장 시각이라 더 짧아도 되지만 같은 값을 쓴다.
SEGMENT_STABLE_LAG = timedelta(hours=3)
SEGMENT_TTL_SECONDS = 30 * 60
MAX_SEGMENT_ENTRIES = 1024
#: 유가 부분 집계 한 문장이 다루는 수집 시각 수. 하루 3회 수집 기준 하루치다.
FUEL_COLLECTIONS_PER_QUERY = 3
_SEGMENT_SQL = {HOUR: "INTERVAL '1 hour'", DAY: "INTERVAL '1 day'"}
_SEGMENT_ORIGIN_SQL = "TIMESTAMPTZ '2000-01-01 00:00:00+00'"

Segment = tuple[datetime, timedelta]
TrafficKey = tuple[str, str]
#: observations, speed_observations, speed_sum, minimum_speed, maximum_speed,
#: free_flow_speed_observations, free_flow_speed_sum, latest_observed_at
TrafficValues = tuple[int, int, float, float | None, float | None, int, float, datetime | None]
IncidentValues = tuple[int, datetime | None]
#: observations, price_sum, minimum_price, maximum_price, latest_observed_at
FuelValues = tuple[int, Decimal, Decimal, Decimal, datetime | None]


def _floor(value: datetime, step: timedelta) -> datetime:
    return SEGMENT_ORIGIN + ((value - SEGMENT_ORIGIN) // step) * step


def _ceil(value: datetime, step: timedelta) -> datetime:
    floored = _floor(value, step)
    return floored if floored == value else floored + step


@dataclass(frozen=True, slots=True)
class SegmentPlan:
    """`[start, ∞)`를 직접 읽을 머리 `[start, head_end)`, 캐시 구간들, 직접 읽을 꼬리 `[tail_start, ∞)`로 나눈다."""

    head_end: datetime
    segments: tuple[Segment, ...]
    tail_start: datetime


def plan_segments(start: datetime, stable_end: datetime) -> SegmentPlan:
    """정시·자정에 맞춘 캐시 구간을 고른다. 하루가 통째로 들어가면 하루 구간, 아니면 1시간 구간이다."""
    first = _ceil(start, HOUR)
    last = _floor(stable_end, HOUR)
    if last <= first:
        return SegmentPlan(head_end=start, segments=(), tail_start=start)
    segments: list[Segment] = []
    cursor = first
    while cursor < last:
        if _floor(cursor, DAY) == cursor and cursor + DAY <= last:
            segments.append((cursor, DAY))
            cursor += DAY
        else:
            segments.append((cursor, HOUR))
            cursor += HOUR
    return SegmentPlan(head_end=first, segments=tuple(segments), tail_start=last)


def _contiguous_runs(segments: Iterable[Segment]) -> list[tuple[timedelta, datetime, datetime]]:
    """같은 길이로 이어지는 구간을 한 문장으로 읽도록 묶는다(빈틈을 넘어 읽지 않는다)."""
    runs: list[tuple[timedelta, datetime, datetime]] = []
    for start, length in sorted(segments):
        if runs and runs[-1][0] == length and runs[-1][2] == start:
            runs[-1] = (length, runs[-1][1], start + length)
        else:
            runs.append((length, start, start + length))
    return runs


@dataclass(slots=True)
class _FuelGeneration:
    key: tuple[Any, ...]
    #: 이 시각 이상인 모든 수집 시각의 부분 집계가 있다. None이면 아직 아무것도 없다.
    covered_from: datetime | None = None
    partials: dict[datetime, dict[str, FuelValues]] = field(default_factory=dict)
    #: 유종 → 주유소 → 가격 행의 마지막 수집 시각(덮은 범위 안).
    station_latest: dict[str, dict[int, datetime]] = field(default_factory=dict)


class TransportStatisticsPartials:
    """프로세스 안 부분 집계 캐시. API는 단일 프로세스·단일 event loop이라 잠금 없이 쓴다(동시 미적중은 같은 값을 쓴다)."""

    def __init__(self, *, ttl_seconds: float = SEGMENT_TTL_SECONDS, max_entries: int = MAX_SEGMENT_ENTRIES) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._segments: OrderedDict[tuple[str, Segment], tuple[float, dict[Any, Any]]] = OrderedDict()
        self.fuel: _FuelGeneration | None = None

    def segment(self, kind: str, segment: Segment) -> dict[Any, Any] | None:
        key = (kind, segment)
        entry = self._segments.get(key)
        if entry is None:
            return None
        if time.monotonic() - entry[0] > self.ttl_seconds:
            self._segments.pop(key, None)
            return None
        self._segments.move_to_end(key)
        return entry[1]

    def store_segment(self, kind: str, segment: Segment, values: dict[Any, Any]) -> None:
        key = (kind, segment)
        self._segments[key] = (time.monotonic(), values)
        self._segments.move_to_end(key)
        while len(self._segments) > self.max_entries:
            self._segments.popitem(last=False)


def _is_postgresql(session: AsyncSession) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _segment_bin(column: Any, length: timedelta) -> Any:
    # 간격·기준 시각을 bind 변수 없이 써야 SELECT와 GROUP BY의 식이 같은 문장이 된다.
    return func.date_bin(literal_column(_SEGMENT_SQL[length]), column, literal_column(_SEGMENT_ORIGIN_SQL))


async def _cached_segments(
    session: AsyncSession,
    partials: TransportStatisticsPartials,
    kind: str,
    segments: Sequence[Segment],
    fetch_run: Callable[[AsyncSession, timedelta, datetime, datetime], Awaitable[dict[datetime, dict[Any, Any]]]],
) -> list[dict[Any, Any]]:
    found: dict[Segment, dict[Any, Any]] = {}
    missing: list[Segment] = []
    for segment in segments:
        values = partials.segment(kind, segment)
        if values is None:
            missing.append(segment)
        else:
            found[segment] = values
    for length, run_start, run_end in _contiguous_runs(missing):
        by_start = await fetch_run(session, length, run_start, run_end)
        cursor = run_start
        while cursor < run_end:
            values = by_start.get(cursor, {})
            partials.store_segment(kind, (cursor, length), values)
            found[(cursor, length)] = values
            cursor += length
    return [found[segment] for segment in segments]


# ---------------------------------------------------------------- 교통


def _traffic_aggregate_columns() -> list[Any]:
    table = HighwayTrafficFiveMinuteStatistic
    return [
        func.sum(table.observations).label("observations"),
        func.sum(table.speed_observations).label("speed_observations"),
        func.sum(table.speed_sum).label("speed_sum"),
        func.min(table.minimum_speed).label("minimum_speed"),
        func.max(table.maximum_speed).label("maximum_speed"),
        func.sum(table.free_flow_speed_observations).label("free_flow_speed_observations"),
        func.sum(table.free_flow_speed_sum).label("free_flow_speed_sum"),
        func.max(table.latest_observed_at).label("latest_observed_at"),
    ]


def _traffic_values(row: Any) -> TrafficValues:
    return (
        int(row.observations or 0),
        int(row.speed_observations or 0),
        float(row.speed_sum or 0.0),
        row.minimum_speed,
        row.maximum_speed,
        int(row.free_flow_speed_observations or 0),
        float(row.free_flow_speed_sum or 0.0),
        row.latest_observed_at,
    )


async def _fetch_traffic_run(
    session: AsyncSession, length: timedelta, start: datetime, end: datetime,
) -> dict[datetime, dict[TrafficKey, TrafficValues]]:
    table = HighwayTrafficFiveMinuteStatistic
    segment_start = _segment_bin(table.bucket_start, length)
    rows = (
        await session.execute(
            select(segment_start.label("segment_start"), table.route_no_key, table.direction_key,
                   *_traffic_aggregate_columns())
            .where(table.bucket_start >= start, table.bucket_start < end)
            .group_by(segment_start, table.route_no_key, table.direction_key)
        )
    ).all()
    result: dict[datetime, dict[TrafficKey, TrafficValues]] = {}
    for row in rows:
        result.setdefault(row.segment_start, {})[(row.route_no_key, row.direction_key)] = _traffic_values(row)
    return result


def _raw_traffic_query(cutoff: datetime, route_no: str | None) -> Any:
    query = (
        select(
            HighwayTrafficSnapshot.route_no,
            HighwayTrafficSnapshot.direction,
            func.count().label("observations"),
            func.avg(HighwayTrafficSnapshot.speed).label("average_speed"),
            func.min(HighwayTrafficSnapshot.speed).label("minimum_speed"),
            func.max(HighwayTrafficSnapshot.speed).label("maximum_speed"),
            func.avg(HighwayTrafficSnapshot.free_flow_speed).label("average_free_flow_speed"),
            func.max(HighwayTrafficSnapshot.observed_at).label("latest_observed_at"),
        )
        .where(HighwayTrafficSnapshot.observed_at >= cutoff)
    )
    if route_no:
        query = query.where(HighwayTrafficSnapshot.route_no == route_no)
    return query.group_by(HighwayTrafficSnapshot.route_no, HighwayTrafficSnapshot.direction).order_by(
        HighwayTrafficSnapshot.route_no, HighwayTrafficSnapshot.direction,
    )


class _TrafficTotals:
    def __init__(self) -> None:
        self.values: dict[TrafficKey, list[Any]] = {}

    def merge(self, key: TrafficKey, values: TrafficValues) -> None:
        current = self.values.get(key)
        if current is None:
            self.values[key] = list(values)
            return
        for index in (0, 1, 2, 5, 6):
            current[index] += values[index]
        for index, reducer in ((3, min), (4, max)):
            candidate = values[index]
            if candidate is not None:
                current[index] = candidate if current[index] is None else reducer(current[index], candidate)
        latest = values[7]
        if latest is not None and (current[7] is None or latest > current[7]):
            current[7] = latest

    def rows(self) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                route_no=route_key or None,
                direction=direction_key or None,
                observations=values[0],
                average_speed=values[2] / values[1] if values[1] else None,
                minimum_speed=values[3],
                maximum_speed=values[4],
                average_free_flow_speed=values[6] / values[5] if values[5] else None,
                latest_observed_at=values[7],
            )
            for (route_key, direction_key), values in sorted(self.values.items())
        ]


async def traffic_statistics_rows(
    session: AsyncSession,
    partials: TransportStatisticsPartials | None,
    *,
    cutoff: datetime,
    route_no: str | None,
    now: datetime,
) -> list[Any]:
    """5분 사전 집계와 시작 경계의 원본만 결합해 정확한 통계를 만든다.

    사전 집계가 없는 SQLite 단위 시험/첫 배포 직후에는 원본 집계를 그대로 실행한다. 운영 PostgreSQL에서는
    시작 경계 최대 5분의 원본 행과, 캐시 구간 밖 5분 집계(머리 1시간 미만 + 최근 몇 시간)만 읽는다.
    """
    table = HighwayTrafficFiveMinuteStatistic
    bucket_start = _floor(cutoff, FIVE_MINUTES)
    first_complete_bucket = bucket_start + FIVE_MINUTES
    totals = _TrafficTotals()

    def accept(key: TrafficKey) -> bool:
        return not route_no or key[0] == route_no

    if partials is not None and _is_postgresql(session):
        plan = plan_segments(first_complete_bucket, now - SEGMENT_STABLE_LAG)
        for values_by_key in await _cached_segments(session, partials, "traffic", plan.segments, _fetch_traffic_run):
            for key, values in values_by_key.items():
                if accept(key):
                    totals.merge(key, values)
        live_filter = table.bucket_start >= plan.tail_start
        if plan.head_end > first_complete_bucket:
            live_filter = or_(and_(table.bucket_start >= first_complete_bucket, table.bucket_start < plan.head_end),
                              live_filter)
    else:
        live_filter = table.bucket_start >= first_complete_bucket
    live_query = select(table.route_no_key, table.direction_key, *_traffic_aggregate_columns()).where(live_filter)
    if route_no:
        live_query = live_query.where(table.route_no_key == route_no)
    for row in (await session.execute(live_query.group_by(table.route_no_key, table.direction_key))).all():
        totals.merge((row.route_no_key, row.direction_key), _traffic_values(row))

    if not totals.values:
        return list((await session.execute(_raw_traffic_query(cutoff, route_no))).all())

    snapshot = HighwayTrafficSnapshot
    boundary_query = select(
        snapshot.route_no,
        snapshot.direction,
        func.count().label("observations"),
        func.count(snapshot.speed).label("speed_observations"),
        func.sum(snapshot.speed).label("speed_sum"),
        func.min(snapshot.speed).label("minimum_speed"),
        func.max(snapshot.speed).label("maximum_speed"),
        func.count(snapshot.free_flow_speed).label("free_flow_speed_observations"),
        func.sum(snapshot.free_flow_speed).label("free_flow_speed_sum"),
        func.max(snapshot.observed_at).label("latest_observed_at"),
    ).where(snapshot.observed_at >= cutoff, snapshot.observed_at < first_complete_bucket)
    if route_no:
        boundary_query = boundary_query.where(snapshot.route_no == route_no)
    for row in (await session.execute(boundary_query.group_by(snapshot.route_no, snapshot.direction))).all():
        totals.merge((row.route_no or "", row.direction or ""), _traffic_values(row))
    return totals.rows()


# ---------------------------------------------------------------- 돌발


async def _fetch_incident_run(
    session: AsyncSession, length: timedelta, start: datetime, end: datetime,
) -> dict[datetime, dict[str | None, IncidentValues]]:
    table = HighwayIncidentSnapshot
    segment_start = _segment_bin(table.observed_at, length)
    rows = (
        await session.execute(
            select(segment_start.label("segment_start"), table.route_no, func.count().label("incidents"),
                   func.max(table.observed_at).label("latest_observed_at"))
            .where(table.observed_at >= start, table.observed_at < end)
            .group_by(segment_start, table.route_no)
        )
    ).all()
    result: dict[datetime, dict[str | None, IncidentValues]] = {}
    for row in rows:
        result.setdefault(row.segment_start, {})[row.route_no] = (int(row.incidents), row.latest_observed_at)
    return result


async def incident_statistics_rows(
    session: AsyncSession,
    partials: TransportStatisticsPartials | None,
    *,
    cutoff: datetime,
    route_no: str | None,
    now: datetime,
) -> list[Any]:
    table = HighwayIncidentSnapshot
    if partials is None or not _is_postgresql(session):
        query = select(table.route_no, func.count().label("incidents"),
                       func.max(table.observed_at).label("latest_observed_at")).where(table.observed_at >= cutoff)
        if route_no:
            query = query.where(table.route_no == route_no)
        return list((await session.execute(query.group_by(table.route_no).order_by(table.route_no))).all())

    totals: dict[str | None, list[Any]] = {}

    def merge(key: str | None, incidents: int, latest: datetime | None) -> None:
        current = totals.setdefault(key, [0, None])
        current[0] += incidents
        if latest is not None and (current[1] is None or latest > current[1]):
            current[1] = latest

    plan = plan_segments(cutoff, now - SEGMENT_STABLE_LAG)
    for values_by_route in await _cached_segments(session, partials, "incidents", plan.segments, _fetch_incident_run):
        for key, (incidents, latest) in values_by_route.items():
            if not route_no or key == route_no:
                merge(key, incidents, latest)
    live_filter = table.observed_at >= plan.tail_start
    if plan.head_end > cutoff:
        live_filter = or_(and_(table.observed_at >= cutoff, table.observed_at < plan.head_end), live_filter)
    live_query = select(table.route_no, func.count().label("incidents"),
                        func.max(table.observed_at).label("latest_observed_at")).where(live_filter)
    if route_no:
        live_query = live_query.where(table.route_no == route_no)
    for row in (await session.execute(live_query.group_by(table.route_no))).all():
        merge(row.route_no, int(row.incidents), row.latest_observed_at)
    # 옛 SQL `ORDER BY route_no`와 같은 순서: NULL은 끝.
    return [
        SimpleNamespace(route_no=key, incidents=values[0], latest_observed_at=values[1])
        for key, values in sorted(totals.items(), key=lambda item: (item[0] is None, item[0] or ""))
    ]


# ---------------------------------------------------------------- 유가


def _direct_fuel_query(cutoff: datetime) -> Any:
    return (
        select(
            FuelPriceSnapshot.product_code,
            func.count(func.distinct(FuelPriceSnapshot.fuel_station_id)).label("stations"),
            func.count().label("observations"),
            func.avg(FuelPriceSnapshot.price).label("average_price"),
            func.min(FuelPriceSnapshot.price).label("minimum_price"),
            func.max(FuelPriceSnapshot.price).label("maximum_price"),
            func.max(FuelPriceSnapshot.observed_at).label("latest_observed_at"),
            func.max(FuelPriceSnapshot.collected_at).label("latest_collected_at"),
        )
        .where(FuelPriceSnapshot.collected_at >= cutoff, FuelPriceSnapshot.price.is_not(None))
        .group_by(FuelPriceSnapshot.product_code)
        .order_by(FuelPriceSnapshot.product_code)
    )


async def _fuel_generation_key(session: AsyncSession) -> tuple[Any, ...]:
    """유가 원본이 바뀌면 반드시 달라지는 값. 저장 경로는 원본과 같은 transaction에서 이 상태 행을 갱신한다."""
    state = (
        await session.execute(
            select(TransportCollectionState.updated_at, TransportCollectionState.last_success_at)
            .where(TransportCollectionState.source == OPINET_SOURCE)
        )
    ).first()
    max_id = await session.scalar(select(func.max(FuelPriceSnapshot.id)))
    return (tuple(state) if state is not None else None, max_id)


_COLLECTED_AT_STEP = (
    "SELECT f.collected_at FROM fuel_price_snapshots f WHERE f.price IS NOT NULL AND f.collected_at {op} {bound}"
    "{upper} ORDER BY f.collected_at LIMIT 1"
)


async def _collected_at_values(session: AsyncSession, lower: datetime, upper: datetime | None) -> list[datetime]:
    """`[lower, upper)`의 서로 다른 수집 시각. 부분 인덱스를 한 칸씩 건너뛰어 읽는다(행 수가 아니라 수집 횟수에 비례)."""
    upper_sql = " AND f.collected_at < :upper" if upper is not None else ""
    first = _COLLECTED_AT_STEP.format(op=">=", bound=":lower", upper=upper_sql)
    step = _COLLECTED_AT_STEP.format(op=">", bound="v.collected_at", upper=upper_sql)
    statement = text(
        f"WITH RECURSIVE v(collected_at) AS (({first}) UNION ALL "
        f"SELECT ({step}) FROM v WHERE v.collected_at IS NOT NULL) "
        "SELECT collected_at FROM v WHERE collected_at IS NOT NULL"
    )
    parameters: dict[str, Any] = {"lower": lower}
    if upper is not None:
        parameters["upper"] = upper
    return list((await session.execute(statement, parameters)).scalars())


async def _load_fuel_partials(session: AsyncSession, generation: _FuelGeneration, values: Sequence[datetime]) -> None:
    table = FuelPriceSnapshot
    rows = (
        await session.execute(
            select(
                table.collected_at,
                table.product_code,
                func.count().label("observations"),
                func.sum(table.price).label("price_sum"),
                func.min(table.price).label("minimum_price"),
                func.max(table.price).label("maximum_price"),
                func.max(table.observed_at).label("latest_observed_at"),
                func.array_agg(table.fuel_station_id).label("stations"),
            )
            .where(table.price.is_not(None), table.collected_at.in_(list(values)))
            .group_by(table.collected_at, table.product_code)
        )
    ).all()
    loaded: dict[datetime, dict[str, FuelValues]] = {value: {} for value in values}
    for row in rows:
        loaded.setdefault(row.collected_at, {})[row.product_code] = (
            int(row.observations), Decimal(row.price_sum), Decimal(row.minimum_price), Decimal(row.maximum_price),
            row.latest_observed_at,
        )
        latest = generation.station_latest.setdefault(row.product_code, {})
        for station_id in row.stations:
            previous = latest.get(station_id)
            if previous is None or row.collected_at > previous:
                latest[station_id] = row.collected_at
    generation.partials.update(loaded)


def _fold_fuel(generation: _FuelGeneration, cutoff: datetime) -> list[SimpleNamespace]:
    totals: dict[str, list[Any]] = {}
    for collected_at, by_product in generation.partials.items():
        if collected_at < cutoff:
            continue
        for product_code, (observations, price_sum, minimum, maximum, latest_observed) in by_product.items():
            current = totals.get(product_code)
            if current is None:
                totals[product_code] = [observations, price_sum, minimum, maximum, latest_observed, collected_at]
                continue
            current[0] += observations
            current[1] += price_sum
            current[2] = min(current[2], minimum)
            current[3] = max(current[3], maximum)
            if latest_observed is not None and (current[4] is None or latest_observed > current[4]):
                current[4] = latest_observed
            current[5] = max(current[5], collected_at)
    rows = []
    for product_code in sorted(totals):
        observations, price_sum, minimum, maximum, latest_observed, latest_collected = totals[product_code]
        with localcontext() as context:
            context.prec = 40
            average = price_sum / observations
        stations = sum(1 for value in generation.station_latest.get(product_code, {}).values() if value >= cutoff)
        rows.append(SimpleNamespace(
            product_code=product_code,
            stations=stations,
            observations=observations,
            average_price=average,
            minimum_price=minimum,
            maximum_price=maximum,
            latest_observed_at=latest_observed,
            latest_collected_at=latest_collected,
        ))
    return rows


async def fuel_price_statistics_rows(
    session: AsyncSession,
    partials: TransportStatisticsPartials | None,
    *,
    cutoff: datetime,
) -> list[Any]:
    if partials is None or not _is_postgresql(session):
        return list((await session.execute(_direct_fuel_query(cutoff))).all())
    for _attempt in range(2):
        key = await _fuel_generation_key(session)
        generation = partials.fuel
        if generation is None or generation.key != key:
            generation = partials.fuel = _FuelGeneration(key=key)
        if generation.covered_from is not None and cutoff >= generation.covered_from:
            return _fold_fuel(generation, cutoff)
        # 시한 초과로 끊긴 앞 요청이 이미 읽은 수집 시각은 건너뛴다(같은 세대 안에서는 값이 같다).
        values = [value for value in await _collected_at_values(session, cutoff, generation.covered_from)
                  if value not in generation.partials]
        for index in range(0, len(values), FUEL_COLLECTIONS_PER_QUERY):
            await _load_fuel_partials(session, generation, values[index:index + FUEL_COLLECTIONS_PER_QUERY])
        # 읽는 도중 수집이 commit했으면 섞인 부분 집계를 버리고(다음 회차가 새 세대로 바꾼다) 한 번 더 읽는다.
        if await _fuel_generation_key(session) != key:
            continue
        if generation.covered_from is None or cutoff < generation.covered_from:
            generation.covered_from = cutoff
        return _fold_fuel(generation, cutoff)
    # 연달아 commit과 겹치면 한 문장(한 snapshot)으로 직접 계산한다.
    return list((await session.execute(_direct_fuel_query(cutoff))).all())
