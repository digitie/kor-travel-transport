"""주차 분석 사전집계의 누적 집계(PARKING-ANALYTICS-INCREMENTAL).

예전 갱신은 공항 수집 run마다 공항별 원본 21일(`parking_snapshots`, 중복 제거 window 정렬)을 다시 읽어 네 metric을 계산했다.
여기서는 원본이 바뀐 (주차장, 관측 범위)만 다시 계산해 작은 파생 표에 두고, 기본 범위 payload는 그 표에서 만든다.

* 변경 표지: `parking_snapshots`의 trigger가 `parking_analytics_dirty`에 넣는다(INSERT·UPDATE·DELETE·TRUNCATE). 갱신은 공항 수집
  lock 아래에서 표지를 `DELETE ... RETURNING`으로 꺼내 같은 transaction에서 반영한다 — 실패하면 표지도 되돌아간다.
  표지와 관측은 같은 transaction에서 commit되므로, 늦게 commit된 관측도 표지와 함께 보인다(관측 id 순서에 기대지 않는다).
* 같은 관측 시각의 중복은 기존 분석과 같은 소스 우선순위(`_ranked_snapshot_values`)로 한 행만 쓴다.
* 결과는 예전 전체 재계산과 같다(`tests/test_parking_analytics_incremental.py`가 무작위 데이터로 고정한다). 단, 10분 칸과
  1시간 묶음을 UTC 격자로 두므로 시간대 오프셋이 정시 단위여야 한다(`rollup_supported`; Asia/Seoul은 늘 참). 아니면 호출자가
  예전 전체 재계산을 쓴다.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import and_, delete, func, insert, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import ensure_tz
from app.models import (
    ParkingAnalyticsDirty,
    ParkingAnalyticsLotHour,
    ParkingAnalyticsLotSlot,
    ParkingAnalyticsObservationCrossing,
    ParkingAnalyticsRollupState,
    ParkingAnalyticsSeriesCrossing,
    ParkingSnapshot,
)
from app.services.analytics import (
    HourAggregate,
    build_threshold_insights_from_down_events,
    build_weekday_hour_patterns_from_aggregates,
    merge_hour_aggregates,
)

UTC = timezone.utc
SLOT = timedelta(minutes=10)
HOUR = timedelta(hours=1)
#: 기본 범위 중 가장 긴 21일 + 10분 여유 + 경계 칸보다 길게 둔다. 이보다 오래된 누적 행은 갱신이 지운다.
ROLLUP_RETENTION = timedelta(days=22)
#: 임계치(잔여면). 관측 사이 통과와 시계열 하향 통과 모두 이 값을 쓴다(`detect_threshold_events*`의 기본값).
THRESHOLDS = (10, 50)
#: 바뀐 범위 앞의 직전 관측을 같은 조회로 찾으려고 더 읽는 폭. 그 안에 관측이 없으면 따로 찾는다.
PREDECESSOR_LOOKBACK = timedelta(hours=6)


def _utc(value: datetime) -> datetime:
    return ensure_tz(value, "UTC").astimezone(UTC)


def floor_slot(value: datetime) -> datetime:
    value = _utc(value)
    return value - timedelta(minutes=value.minute % 10, seconds=value.second, microseconds=value.microsecond)


def ceil_slot(value: datetime) -> datetime:
    floored = floor_slot(value)
    return floored if floored == _utc(value) else floored + SLOT


def floor_hour(value: datetime) -> datetime:
    return _utc(value).replace(minute=0, second=0, microsecond=0)


def ceil_hour(value: datetime) -> datetime:
    floored = floor_hour(value)
    return floored if floored == _utc(value) else floored + HOUR


def rollup_supported(tz_name: str, start: datetime, end: datetime) -> bool:
    """[start, end]의 모든 UTC 1시간 안에서 `tz_name` 오프셋이 정시 단위이고 바뀌지 않는가.

    그래야 UTC 10분 칸이 현지 10분 정렬(`align_to_interval`)과 같고, UTC 1시간 묶음 안의 관측이 모두 같은 현지 요일·시다.
    """
    tz = ZoneInfo(tz_name)
    cursor = floor_hour(start)
    end = _utc(end)
    while cursor <= end:
        head = cursor.astimezone(tz).utcoffset()
        tail = (cursor + HOUR - timedelta(microseconds=1)).astimezone(tz).utcoffset()
        if head is None or head != tail or head % HOUR:
            return False
        cursor += HOUR
    return True


# --- 누적 집계 갱신 -------------------------------------------------------------------------------------------


@dataclass
class RollupSyncResult:
    rebuilt: bool = False
    dirty_markers: int = 0
    lots: int = 0
    slot_rows: int = 0
    hour_rows: int = 0
    observation_crossings: int = 0
    series_crossings: int = 0

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


async def _load_observations(
    session: AsyncSession, lower_bounds: dict[int, datetime], *, chunk_size: int = 200,
) -> dict[int, list[Any]]:
    """주차장별 `observed_at >= 하한` 관측(같은 시각은 소스 우선순위로 한 행)을 시각 순서로.

    정상 갱신은 바뀐 주차장 전체를 한 문장으로 읽는다(각 주차장 몇 분치). 전체 재구성은 주차장마다 22일을 읽으므로
    `chunk_size=1`로 문장을 나눠 수집 엔진의 문장 상한(60초)에 닿지 않게 한다.
    """
    from app.services.analytics_cache import load_compact_analytics_snapshots

    result: dict[int, list[Any]] = defaultdict(list)
    lots = sorted(lower_bounds)
    for start in range(0, len(lots), chunk_size):
        chunk = lots[start:start + chunk_size]
        condition = or_(*(and_(ParkingSnapshot.parking_lot_id == lot, ParkingSnapshot.observed_at >= lower_bounds[lot])
                          for lot in chunk))
        for row in await load_compact_analytics_snapshots(session, [condition]):
            result[row.parking_lot_id].append(row)
    return result


async def _load_predecessor(session: AsyncSession, parking_lot_id: int, before: datetime) -> Any | None:
    from app.services.analytics_cache import load_compact_analytics_snapshots

    observed_at = await session.scalar(select(func.max(ParkingSnapshot.observed_at)).where(
        ParkingSnapshot.parking_lot_id == parking_lot_id, ParkingSnapshot.observed_at < before,
    ))
    if observed_at is None:
        return None
    rows = await load_compact_analytics_snapshots(session, [
        ParkingSnapshot.parking_lot_id == parking_lot_id, ParkingSnapshot.observed_at == observed_at,
    ])
    return rows[0] if rows else None


def _crossings(previous_available: int, current_available: int) -> Iterable[tuple[int, str]]:
    """`detect_threshold_events`와 같은 판정·순서(임계치 순, 한 임계치에는 하나)."""
    for threshold in THRESHOLDS:
        if previous_available >= threshold > current_available:
            yield threshold, "down"
        if previous_available < threshold <= current_available:
            yield threshold, "up"


def _range_condition(column_lot, column_time, ranges: list[tuple[int, datetime, datetime | None]]):
    terms = []
    for lot, low, high in ranges:
        term = and_(column_lot == lot, column_time >= low)
        if high is not None:
            term = and_(term, column_time <= high)
        terms.append(term)
    return or_(*terms)


async def _delete_ranges(session: AsyncSession, table, column_lot, column_time, ranges) -> None:
    for start in range(0, len(ranges), 200):
        await session.execute(delete(table).where(_range_condition(column_lot, column_time, ranges[start:start + 200])))


async def _insert_rows(session: AsyncSession, table, rows: list[dict[str, Any]]) -> None:
    # executemany(asyncpg는 한 prepared statement를 pipeline으로). 여러 행 VALUES 문장은 SQL 컴파일이 커서 전체 재구성에서
    # 3배 느렸다(2026-12-11 로컬 측정).
    for start in range(0, len(rows), 2000):
        await session.execute(insert(table), rows[start:start + 2000])


TRIGGER_NAMES = (
    "trg_parking_analytics_dirty_insert", "trg_parking_analytics_dirty_update",
    "trg_parking_analytics_dirty_delete", "trg_parking_analytics_dirty_truncate",
)
_TRIGGER_STATE = text("""
SELECT current_setting('session_replication_role') AS replication,
    (SELECT count(*) FROM pg_trigger t
     WHERE t.tgrelid = to_regclass('public.parking_snapshots') AND NOT t.tgisinternal
       AND t.tgname = ANY(CAST(:names AS text[])) AND t.tgenabled = 'O'
       AND t.tgfoid = to_regprocedure('public.parking_analytics_mark_dirty()')) AS enabled,
    (SELECT string_agg(t.tgname || ':' || t.xmin::text || ':' || t.tgenabled::text, ',' ORDER BY t.tgname)
     FROM pg_trigger t
     WHERE t.tgrelid = to_regclass('public.parking_snapshots') AND t.tgname = ANY(CAST(:names AS text[])))
    || '|' || coalesce((SELECT xmin::text FROM pg_proc
                        WHERE oid = to_regprocedure('public.parking_analytics_mark_dirty()')), '-') AS fingerprint
""")


class RollupUntrusted(RuntimeError):
    """변경 표지 trigger를 믿을 수 없다(없음·꺼짐·이 세션이 replica 역할). 호출자는 원본 계산으로 대체한다."""


async def reset_rollup_markers(session: AsyncSession) -> None:
    """누적 집계를 쓰지 않는 갱신(시간대·trigger 불신)에서 표지가 끝없이 쌓이지 않게 비우고 전체 재구성 표지 하나만 남긴다.

    다시 누적 집계를 쓰게 되면 그 표지로 처음부터 다시 만든다(그 사이 쌓인 변경 범위는 필요 없다).
    """
    await session.execute(delete(ParkingAnalyticsDirty))
    session.add(ParkingAnalyticsDirty(parking_lot_id=None))
    await session.flush()


async def _check_triggers(session: AsyncSession) -> bool:
    """PostgreSQL trigger 네 개가 켜져 있는지 확인하고, 정의가 직전 갱신 뒤 바뀌었으면 True(전체 재구성 필요)."""
    if session.bind is None or session.bind.dialect.name != "postgresql":
        return False
    row = (await session.execute(_TRIGGER_STATE, {"names": list(TRIGGER_NAMES)})).one()
    if row.replication != "origin" or row.enabled != len(TRIGGER_NAMES):
        raise RollupUntrusted(f"replication={row.replication} enabled_triggers={row.enabled}")
    state = await session.get(ParkingAnalyticsRollupState, 1)
    if state is None:
        session.add(ParkingAnalyticsRollupState(id=1, trigger_fingerprint=row.fingerprint, updated_at=func.now()))
        await session.flush()
        return True
    if state.trigger_fingerprint != row.fingerprint:
        # 꺼졌다 켜졌거나 다시 만들어졌다 — 그 사이의 원본 변경은 표지가 없을 수 있다.
        state.trigger_fingerprint = row.fingerprint
        state.updated_at = func.now()
        await session.flush()
        return True
    return False


async def sync_parking_analytics_rollups(session: AsyncSession, *, now: datetime) -> RollupSyncResult:
    """변경 표지를 꺼내 바뀐 범위의 누적 집계를 다시 계산하고, 보존 기간이 지난 행을 지운다.

    PostgreSQL에서 표지 trigger를 믿을 수 없으면 `RollupUntrusted`를 낸다(아무것도 쓰지 않는다).
    """
    result = RollupSyncResult()
    horizon = _utc(now) - ROLLUP_RETENTION
    trigger_changed = await _check_triggers(session)
    markers = (await session.execute(delete(ParkingAnalyticsDirty).returning(
        ParkingAnalyticsDirty.parking_lot_id, ParkingAnalyticsDirty.airport_id,
        ParkingAnalyticsDirty.observed_from, ParkingAnalyticsDirty.observed_to,
    ))).all()
    result.dirty_markers = len(markers)
    ranges: dict[tuple[int, int], tuple[datetime, datetime]] = {}
    if trigger_changed or any(marker.parking_lot_id is None for marker in markers):
        result.rebuilt = True
        for table in (ParkingAnalyticsLotSlot, ParkingAnalyticsLotHour, ParkingAnalyticsObservationCrossing,
                      ParkingAnalyticsSeriesCrossing):
            await session.execute(delete(table))
        spans = (await session.execute(select(
            ParkingSnapshot.parking_lot_id, ParkingSnapshot.airport_id,
            func.min(ParkingSnapshot.observed_at), func.max(ParkingSnapshot.observed_at),
        ).where(ParkingSnapshot.observed_at >= horizon).group_by(
            ParkingSnapshot.parking_lot_id, ParkingSnapshot.airport_id,
        ))).all()
        markers = [(lot, airport, low, high) for lot, airport, low, high in spans]
    for lot, airport, low, high in markers:
        low, high = _utc(low), _utc(high)
        if high < horizon:
            # 보존 하한(22일)보다 오래된 변경만 있는 표지다. 읽는 창은 모두 21일 + 30분 안이고, 그 창의 값은 하한 뒤 관측만으로
            # 정해진다 — 관측 사이 통과는 직전 관측 시각이 창 안이어야 쓰이고, 늦게 온 22일 전 관측이 창 안 두 관측 사이에
            # 끼어들 수는 없다(그 둘보다 이르다). 그래서 버려도 어떤 payload도 바뀌지 않는다.
            continue
        low = max(low, horizon)
        current = ranges.get((lot, airport))
        ranges[(lot, airport)] = (low, high) if current is None else (min(current[0], low), max(current[1], high))
    if ranges:
        await _recompute_ranges(session, ranges, horizon, result, chunk_size=1 if result.rebuilt else 200)
    await _prune(session, horizon)
    return result


async def _recompute_ranges(
    session: AsyncSession,
    ranges: dict[tuple[int, int], tuple[datetime, datetime]],
    horizon: datetime,
    result: RollupSyncResult,
    *,
    chunk_size: int,
) -> None:
    lower_bounds: dict[int, datetime] = {}
    for (lot, _airport), (low, _high) in ranges.items():
        bound = min(floor_hour(low), ceil_slot(low) - SLOT) - PREDECESSOR_LOOKBACK
        lower_bounds[lot] = min(bound, lower_bounds.get(lot, bound))
    observations = await _load_observations(session, lower_bounds, chunk_size=chunk_size)
    first_slot = ceil_slot(horizon)

    slot_rows: list[dict[str, Any]] = []
    hour_rows: list[dict[str, Any]] = []
    crossing_rows: list[dict[str, Any]] = []
    slot_deletes: list[tuple[int, datetime, datetime | None]] = []
    hour_deletes: list[tuple[int, datetime, datetime | None]] = []
    crossing_deletes: list[tuple[int, datetime, datetime | None]] = []
    series_ranges: dict[int, tuple[datetime, datetime]] = {}
    series_lots: dict[int, set[int]] = defaultdict(set)

    for (lot, airport), (low, high) in sorted(ranges.items()):
        rows = [row for row in observations.get(lot, []) if row.airport_id == airport]
        times = [_utc(row.observed_at) for row in rows]

        # 10분 칸: 관측 o는 [o, o+10분]의 칸 값에 들어간다.
        slot_low, slot_high = max(ceil_slot(low), first_slot), floor_slot(high + SLOT)
        if slot_low <= slot_high:
            slot_deletes.append((lot, slot_low, slot_high))
            slot_at = slot_low
            while slot_at <= slot_high:
                index = bisect_right(times, slot_at) - 1
                if index >= 0 and times[index] >= slot_at - SLOT:
                    row = rows[index]
                    slot_rows.append({
                        "parking_lot_id": lot, "slot_at": slot_at, "airport_id": airport,
                        "observed_at": times[index], "available_spaces": row.available_spaces,
                        "occupied_spaces": row.occupied_spaces, "total_spaces": row.total_spaces,
                    })
                slot_at += SLOT
            current = series_ranges.get(airport)
            series_ranges[airport] = (slot_low, slot_high) if current is None else (
                min(current[0], slot_low), max(current[1], slot_high))
            series_lots[airport].add(lot)

        # 1시간 묶음.
        hour_low, hour_high = floor_hour(low), floor_hour(high)
        hour_deletes.append((lot, hour_low, hour_high))
        hours: dict[datetime, HourAggregate] = {}
        for index in range(bisect_left(times, hour_low), bisect_left(times, hour_high + HOUR)):
            value = rows[index].available_spaces
            hour_at = floor_hour(times[index])
            hours[hour_at] = merge_hour_aggregates(hours.get(hour_at), HourAggregate(1, value, value, value))
        hour_rows.extend({
            "parking_lot_id": lot, "hour_at": hour_at, "airport_id": airport, "observations": aggregate.count,
            "available_sum": aggregate.total, "available_min": aggregate.minimum, "available_max": aggregate.maximum,
        } for hour_at, aggregate in hours.items())

        # 관측 사이 통과: [low, high]의 관측과 high 뒤 첫 관측의 직전 관측이 바뀔 수 있다.
        start = bisect_left(times, low)
        stop = bisect_right(times, high)
        successor_index = stop if stop < len(times) else None
        crossing_deletes.append((lot, low, times[successor_index] if successor_index is not None else None))
        previous = rows[start - 1] if start > 0 else await _load_predecessor(session, lot, lower_bounds[lot])
        sequence = ([previous] if previous is not None else []) + rows[start:(successor_index + 1
                                                                            if successor_index is not None else None)]
        for before, current_row in zip(sequence, sequence[1:]):
            for threshold, direction in _crossings(before.available_spaces, current_row.available_spaces):
                crossing_rows.append({
                    "parking_lot_id": lot, "crossed_at": _utc(current_row.observed_at), "threshold": threshold,
                    "airport_id": airport, "direction": direction, "previous_observed_at": _utc(before.observed_at),
                    "previous_available_spaces": before.available_spaces,
                    "current_available_spaces": current_row.available_spaces,
                })

    await _delete_ranges(session, ParkingAnalyticsLotSlot.__table__, ParkingAnalyticsLotSlot.parking_lot_id,
                         ParkingAnalyticsLotSlot.slot_at, slot_deletes)
    await _delete_ranges(session, ParkingAnalyticsLotHour.__table__, ParkingAnalyticsLotHour.parking_lot_id,
                         ParkingAnalyticsLotHour.hour_at, hour_deletes)
    await _delete_ranges(session, ParkingAnalyticsObservationCrossing.__table__,
                         ParkingAnalyticsObservationCrossing.parking_lot_id,
                         ParkingAnalyticsObservationCrossing.crossed_at, crossing_deletes)
    await _insert_rows(session, ParkingAnalyticsLotSlot.__table__, slot_rows)
    await _insert_rows(session, ParkingAnalyticsLotHour.__table__, hour_rows)
    await _insert_rows(session, ParkingAnalyticsObservationCrossing.__table__, crossing_rows)
    result.lots = len(ranges)
    result.slot_rows = len(slot_rows)
    result.hour_rows = len(hour_rows)
    result.observation_crossings = len(crossing_rows)

    for airport, (slot_low, slot_high) in sorted(series_ranges.items()):
        result.series_crossings += await _recompute_series_crossings(
            session, airport, sorted(series_lots[airport]), slot_low, slot_high,
        )


async def _recompute_series_crossings(
    session: AsyncSession, airport_id: int, lots: list[int], slot_low: datetime, slot_high: datetime,
) -> int:
    """공항 합계와 바뀐 주차장 시계열의 하향 통과를 [slot_low, slot_high + 10분]에서 다시 계산한다."""
    crossing_high = slot_high + SLOT
    values = (await session.execute(select(
        ParkingAnalyticsLotSlot.parking_lot_id, ParkingAnalyticsLotSlot.slot_at,
        ParkingAnalyticsLotSlot.available_spaces,
    ).where(
        ParkingAnalyticsLotSlot.airport_id == airport_id,
        ParkingAnalyticsLotSlot.slot_at >= slot_low - SLOT,
        ParkingAnalyticsLotSlot.slot_at <= crossing_high,
    ))).all()
    series: dict[int, dict[datetime, int]] = defaultdict(lambda: defaultdict(int))
    for lot, slot_at, available in values:
        slot_at = _utc(slot_at)
        series[0][slot_at] += available
        series[lot][slot_at] += available
    scopes = [0, *lots]
    await session.execute(delete(ParkingAnalyticsSeriesCrossing).where(
        ParkingAnalyticsSeriesCrossing.airport_id == airport_id,
        ParkingAnalyticsSeriesCrossing.scope_lot_id.in_(scopes),
        ParkingAnalyticsSeriesCrossing.crossed_at >= slot_low,
        ParkingAnalyticsSeriesCrossing.crossed_at <= crossing_high,
    ))
    rows = []
    for scope in scopes:
        scope_values = series.get(scope, {})
        slot_at = slot_low
        while slot_at <= crossing_high:
            previous, current = scope_values.get(slot_at - SLOT, 0), scope_values.get(slot_at, 0)
            for threshold, direction in _crossings(previous, current):
                if direction == "down":
                    rows.append({"airport_id": airport_id, "scope_lot_id": scope, "crossed_at": slot_at,
                                 "threshold": threshold, "previous_available_spaces": previous,
                                 "current_available_spaces": current})
            slot_at += SLOT
    await _insert_rows(session, ParkingAnalyticsSeriesCrossing.__table__, rows)
    return len(rows)


async def _prune(session: AsyncSession, horizon: datetime) -> None:
    """보존 하한보다 오래된 누적 행을 지운다. `airport_id IN (공항)` 조건으로 `(airport_id, 시각)` 인덱스 범위를 쓰게 한다 — 시각만으로 거르면
    시각이 앞선 인덱스가 없어 표 전체를 훑는다(매 갱신 지울 행은 주차장마다 칸 한두 개뿐이다)."""
    from app.models import Airport

    airports = list((await session.scalars(select(Airport.id))).all())
    await session.execute(delete(ParkingAnalyticsLotSlot).where(
        ParkingAnalyticsLotSlot.airport_id.in_(airports), ParkingAnalyticsLotSlot.slot_at < horizon))
    await session.execute(delete(ParkingAnalyticsLotHour).where(
        ParkingAnalyticsLotHour.airport_id.in_(airports), ParkingAnalyticsLotHour.hour_at < floor_hour(horizon)))
    await session.execute(delete(ParkingAnalyticsObservationCrossing).where(
        ParkingAnalyticsObservationCrossing.airport_id.in_(airports),
        ParkingAnalyticsObservationCrossing.crossed_at < horizon))
    # 시계열 통과는 기본키가 (airport_id, scope_lot_id, crossed_at)라 공항·범위마다 훑는다. 행 수가 작아(운영 추정 수천) 한 문장으로 둔다.
    await session.execute(delete(ParkingAnalyticsSeriesCrossing).where(
        ParkingAnalyticsSeriesCrossing.crossed_at < horizon))


# --- 누적 집계에서 기본 범위 payload 만들기 ------------------------------------------------------------------------


class SlotValue(NamedTuple):
    observed_at: datetime
    available_spaces: int
    occupied_spaces: int
    total_spaces: int


@dataclass
class AirportRollupParts:
    """한 공항의 범위(None = 공항 전체, 주차장 id)별 네 metric 원자료."""

    timeseries: dict[int | None, list[dict[str, Any]]] = field(default_factory=dict)
    weekday_hour: dict[int | None, list[dict[str, Any]]] = field(default_factory=dict)
    threshold_events: dict[int | None, list[dict[str, Any]]] = field(default_factory=dict)
    threshold_insights: dict[int | None, dict[str, Any]] = field(default_factory=dict)


def _latest_item(latest: datetime, latest_by_lot: dict[int, SlotValue]) -> dict[str, Any]:
    fresh = [value for value in latest_by_lot.values() if latest - value.observed_at <= SLOT]
    return {
        "bucket_at": latest,
        "available_spaces": sum(value.available_spaces for value in fresh),
        "occupied_spaces": sum(value.occupied_spaces for value in fresh),
        "total_spaces": sum(value.total_spaces for value in fresh),
        "lot_observations": len(fresh),
    }


def _series_items(
    slots: dict[int, dict[datetime, SlotValue]], latest_by_lot: dict[int, SlotValue], days: int,
) -> list[dict[str, Any]]:
    """`build_time_series(days, interval=10, future_hours=0)`와 같은 결과. `slots`는 창 하한을 이미 거른 칸 값이다."""
    if not latest_by_lot:
        return []
    latest = max(value.observed_at for value in latest_by_lot.values())
    history = days * 24 * 6
    aligned = floor_slot(latest)
    start = aligned - SLOT * (history - 1)
    sums: dict[datetime, list[int]] = {}
    for lot_slots in slots.values():
        for slot_at, value in lot_slots.items():
            if start <= slot_at <= aligned:
                total = sums.setdefault(slot_at, [0, 0, 0, 0])
                total[0] += value.available_spaces
                total[1] += value.occupied_spaces
                total[2] += value.total_spaces
                total[3] += 1
    items = []
    for index in range(history):
        bucket_at = start + SLOT * index
        available, occupied, total, observations = sums.get(bucket_at, (0, 0, 0, 0))
        items.append({"bucket_at": bucket_at, "available_spaces": available, "occupied_spaces": occupied,
                      "total_spaces": total, "lot_observations": observations})
    latest_item = _latest_item(latest, latest_by_lot)
    if items[-1]["bucket_at"] == latest:
        items[-1] = latest_item
    else:
        items.append(latest_item)
    return items


def _scope_value(slot_values: dict[int, dict[datetime, SlotValue]], lots: Iterable[int], slot_at: datetime) -> int:
    return sum(value.available_spaces for lot in lots
               if (value := slot_values.get(lot, {}).get(slot_at)) is not None)


async def build_airport_parts(
    session: AsyncSession,
    *,
    airport: Any,
    scope_lot_ids: list[int],
    lots: dict[int, Any],
    now: datetime,
    tz_name: str,
    timeseries_days: int,
    weekday_days: int,
    events_days: int,
    events_limit: int,
    insights_days: int,
) -> AirportRollupParts:
    """누적 집계 표에서 공항 전체와 `scope_lot_ids` 범위의 기본 payload 원자료를 만든다(원본 21일을 읽지 않는다)."""
    now = _utc(now)
    tz = ZoneInfo(tz_name)
    airport_lots = sorted(lot.id for lot in lots.values() if lot.airport_id == airport.id)
    scopes: list[int | None] = [None, *scope_lot_ids]

    def scope_lots(scope: int | None) -> list[int]:
        return airport_lots if scope is None else [scope]

    parts = AirportRollupParts()

    # 시계열(7일): 하한은 기존 원본 조회처럼 창 + 10분 여유. 칸 t의 값은 [t-10분, t]의 마지막 관측이므로
    # 관측 시각이 하한 이상인 칸만 쓰면 하한으로 잘린 원본에서 계산한 값과 같다.
    timeseries_cutoff = now - timedelta(days=timeseries_days) - SLOT
    recent: dict[int, dict[datetime, SlotValue]] = defaultdict(dict)
    for lot, slot_at, observed_at, available, occupied, total in (await session.execute(select(
        ParkingAnalyticsLotSlot.parking_lot_id, ParkingAnalyticsLotSlot.slot_at, ParkingAnalyticsLotSlot.observed_at,
        ParkingAnalyticsLotSlot.available_spaces, ParkingAnalyticsLotSlot.occupied_spaces,
        ParkingAnalyticsLotSlot.total_spaces,
    ).where(
        ParkingAnalyticsLotSlot.airport_id == airport.id,
        ParkingAnalyticsLotSlot.slot_at >= timeseries_cutoff,
        ParkingAnalyticsLotSlot.observed_at >= timeseries_cutoff,
    ))).all():
        recent[lot][_utc(slot_at)] = SlotValue(_utc(observed_at), available, occupied, total)
    recent_latest = {lot: max(values.values()) for lot, values in recent.items() if values}
    for scope in scopes:
        members = scope_lots(scope)
        parts.timeseries[scope] = _series_items(
            {lot: recent[lot] for lot in members if lot in recent},
            {lot: recent_latest[lot] for lot in members if lot in recent_latest},
            timeseries_days,
        )

    # 요일×시간(14일): 하한 뒤 첫 정시부터는 1시간 묶음, 그 앞 조각 시간은 원본(1시간 미만)을 읽는다.
    weekday_cutoff = now - timedelta(days=weekday_days)
    first_hour = ceil_hour(weekday_cutoff)
    hour_aggregates: dict[int, dict[tuple[int, int], HourAggregate]] = defaultdict(dict)

    def add_hour(lot: int, local: datetime, aggregate: HourAggregate) -> None:
        key = (local.weekday(), local.hour)
        hour_aggregates[lot][key] = merge_hour_aggregates(hour_aggregates[lot].get(key), aggregate)

    for lot, hour_at, count, total, minimum, maximum in (await session.execute(select(
        ParkingAnalyticsLotHour.parking_lot_id, ParkingAnalyticsLotHour.hour_at, ParkingAnalyticsLotHour.observations,
        ParkingAnalyticsLotHour.available_sum, ParkingAnalyticsLotHour.available_min,
        ParkingAnalyticsLotHour.available_max,
    ).where(
        ParkingAnalyticsLotHour.airport_id == airport.id, ParkingAnalyticsLotHour.hour_at >= first_hour,
    ))).all():
        add_hour(lot, _utc(hour_at).astimezone(tz), HourAggregate(count, int(total), minimum, maximum))
    if weekday_cutoff < first_hour:
        from app.services.analytics_cache import load_compact_analytics_snapshots

        for row in await load_compact_analytics_snapshots(session, [
            ParkingSnapshot.airport_id == airport.id,
            ParkingSnapshot.observed_at >= weekday_cutoff,
            ParkingSnapshot.observed_at < first_hour,
        ]):
            value = row.available_spaces
            add_hour(row.parking_lot_id, _utc(row.observed_at).astimezone(tz), HourAggregate(1, value, value, value))
    for scope in scopes:
        merged: dict[tuple[int, int], HourAggregate] = {}
        for lot in scope_lots(scope):
            for key, aggregate in hour_aggregates.get(lot, {}).items():
                merged[key] = merge_hour_aggregates(merged.get(key), aggregate)
        parts.weekday_hour[scope] = build_weekday_hour_patterns_from_aggregates(merged)

    # 임계치 이벤트(14일): 창 안의 두 연속 관측 사이 통과 = 직전 관측이 하한 이상인 통과.
    events_cutoff = now - timedelta(days=events_days)
    crossing = ParkingAnalyticsObservationCrossing
    for scope in scopes:
        query = select(
            crossing.parking_lot_id, crossing.crossed_at, crossing.threshold, crossing.direction,
            crossing.previous_available_spaces, crossing.current_available_spaces,
        ).where(crossing.previous_observed_at >= events_cutoff)
        query = query.where(crossing.airport_id == airport.id) if scope is None else query.where(
            crossing.parking_lot_id == scope)
        query = query.order_by(crossing.crossed_at.desc(), crossing.parking_lot_id, crossing.threshold).limit(
            events_limit)
        parts.threshold_events[scope] = [
            {
                "parking_lot_id": lot,
                "parking_lot_name": lots[lot].name,
                "airport_code": airport.code,
                "airport_name": airport.name_ko,
                "threshold": threshold,
                "direction": direction,
                "crossed_at": _utc(crossed_at),
                "previous_available_spaces": previous,
                "current_available_spaces": current,
            }
            for lot, crossed_at, threshold, direction, previous, current in (await session.execute(query)).all()
            if lot in lots
        ]

    # 임계치 인사이트(21일): 21일 합계 시계열의 하향 통과. 하한 근처 칸(하한 + 20분 미만)과 마지막 칸·최신 관측 항목은
    # 하한을 지킨 칸 값으로 직접 계산하고, 나머지는 저장한 통과를 쓴다(그 칸들은 하한과 무관하게 같은 값이다).
    insights_cutoff = now - timedelta(days=insights_days) - SLOT
    latest_21: dict[int, SlotValue] = {}
    for lot in airport_lots:
        if lot in recent_latest:
            latest_21[lot] = recent_latest[lot]  # 7일 하한 이상의 최신 관측이 곧 그 주차장의 최신 관측이다.
            continue
        row = (await session.execute(select(
            ParkingAnalyticsLotSlot.observed_at, ParkingAnalyticsLotSlot.available_spaces,
            ParkingAnalyticsLotSlot.occupied_spaces, ParkingAnalyticsLotSlot.total_spaces,
        ).where(
            ParkingAnalyticsLotSlot.parking_lot_id == lot, ParkingAnalyticsLotSlot.observed_at >= insights_cutoff,
        ).order_by(ParkingAnalyticsLotSlot.slot_at.desc()).limit(1))).first()
        if row is not None:
            latest_21[lot] = SlotValue(_utc(row[0]), row[1], row[2], row[3])
    anchors: dict[int | None, tuple[datetime, datetime, datetime]] = {}
    for scope in scopes:
        members = [lot for lot in scope_lots(scope) if lot in latest_21]
        if members:
            latest = max(latest_21[lot].observed_at for lot in members)
            aligned = floor_slot(latest)
            anchors[scope] = (latest, aligned, aligned - SLOT * (insights_days * 24 * 6 - 1))
    exact_from = insights_cutoff + 2 * SLOT  # 이 시각 이상의 통과는 저장값과 같다.
    needed: set[datetime] = set()
    slot_at = ceil_slot(insights_cutoff)
    while slot_at < exact_from:
        needed.add(slot_at)
        slot_at += SLOT
    for _latest, aligned, _start in anchors.values():
        needed.update((aligned - SLOT, aligned))
    exact: dict[int, dict[datetime, SlotValue]] = defaultdict(dict)
    if needed:
        for lot, slot_at, observed_at, available, occupied, total in (await session.execute(select(
            ParkingAnalyticsLotSlot.parking_lot_id, ParkingAnalyticsLotSlot.slot_at,
            ParkingAnalyticsLotSlot.observed_at, ParkingAnalyticsLotSlot.available_spaces,
            ParkingAnalyticsLotSlot.occupied_spaces, ParkingAnalyticsLotSlot.total_spaces,
        ).where(
            ParkingAnalyticsLotSlot.airport_id == airport.id,
            ParkingAnalyticsLotSlot.slot_at.in_(sorted(needed)),
            ParkingAnalyticsLotSlot.observed_at >= insights_cutoff,
        ))).all():
            exact[lot][_utc(slot_at)] = SlotValue(_utc(observed_at), available, occupied, total)
    stored: dict[int, list[tuple[datetime, int, int]]] = defaultdict(list)
    if anchors:
        for scope_lot, crossed_at, threshold, current in (await session.execute(select(
            ParkingAnalyticsSeriesCrossing.scope_lot_id, ParkingAnalyticsSeriesCrossing.crossed_at,
            ParkingAnalyticsSeriesCrossing.threshold, ParkingAnalyticsSeriesCrossing.current_available_spaces,
        ).where(
            ParkingAnalyticsSeriesCrossing.airport_id == airport.id,
            ParkingAnalyticsSeriesCrossing.crossed_at >= exact_from,
        ))).all():
            stored[scope_lot].append((_utc(crossed_at), threshold, current))

    def value_at(members: list[int], slot_at: datetime) -> int:
        return 0 if slot_at < insights_cutoff else _scope_value(exact, members, slot_at)

    def down(previous: int, current: int, crossed_at: datetime) -> list[dict[str, Any]]:
        return [{"threshold": threshold, "direction": "down", "crossed_at": crossed_at,
                 "previous_available_spaces": previous, "current_available_spaces": current}
                for threshold, direction in _crossings(previous, current) if direction == "down"]

    for scope in scopes:
        if scope not in anchors:
            parts.threshold_insights[scope] = build_threshold_insights_from_down_events([], tz_name=tz_name)
            continue
        latest, aligned, start = anchors[scope]
        members = [lot for lot in scope_lots(scope) if lot in latest_21]
        events: list[dict[str, Any]] = []
        for crossed_at, threshold, current in stored.get(0 if scope is None else scope, []):
            if start < crossed_at < aligned:
                events.append({"threshold": threshold, "direction": "down", "crossed_at": crossed_at,
                               "current_available_spaces": current})
        slot_at = start + SLOT
        while slot_at < min(exact_from, aligned):
            events.extend(down(value_at(members, slot_at - SLOT), value_at(members, slot_at), slot_at))
            slot_at += SLOT
        latest_item = _latest_item(latest, {lot: latest_21[lot] for lot in members})
        if latest == aligned:
            events.extend(down(value_at(members, aligned - SLOT), latest_item["available_spaces"], aligned))
        else:
            events.extend(down(value_at(members, aligned - SLOT), value_at(members, aligned), aligned))
            events.extend(down(value_at(members, aligned), latest_item["available_spaces"], latest))
        events.sort(key=lambda event: (event["crossed_at"], THRESHOLDS.index(event["threshold"])))
        parts.threshold_insights[scope] = build_threshold_insights_from_down_events(events, tz_name=tz_name)
    return parts
