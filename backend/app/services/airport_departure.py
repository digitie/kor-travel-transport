"""공항 출발 쪽의 지금 상태. 국내선 혼잡도와 구간별 소요시간(한국공항공사), 인천공항 출국장 대기.

API 프로세스의 반복 작업이 5분마다 받는다(`docs/design/2027-01-02-supplement-data.md`). 자료 네 가지를 `mobility_records`의
`airport-departure`에 한 행씩 둔다. 하나가 실패해도 그 행의 직전 값과 나머지 세 행은 그대로다.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from kortravelcommon.collection_spec import LoopRun, LoopState
from krairport import KrairportClient, get_airport_or_none
from krairport.exceptions import KrairportAuthError, KrairportError
from sqlalchemy import insert, select, text, update

from app.core.time_utils import SEOUL_TZ, now_utc, serialize_utc
from app.models import MobilityRecord as Record
from app.models import ProviderDailyCalls
from app.services.mobility_progress import DailyLimitReached, reserve_call

logger = logging.getLogger(__name__)

DATASET = "airport-departure"
INTERVAL = timedelta(minutes=5)
CHECK_SECONDS = 20
#: 한 회차의 상한. 다음 회차와 겹치지 않는다.
ROUND_SECONDS = 90
#: 기준 시각이 이보다 오래되면 `is_stale`이다. 세 회차를 놓친 길이다.
STALE_AFTER = timedelta(minutes=15)
#: 활용 신청이 필요한 자료를 다시 확인하는 간격.
APPLICATION_RETRY = timedelta(hours=6)
#: 한국공항공사가 모두 비운영이라고 답한 뒤 다시 묻는 간격.
CLOSED_RETRY = timedelta(minutes=30)
#: 한국공항공사 자료를 부르는 시간(KST). 원천은 운영 시간을 주지 않는다. 확인하지 못한 가정이다.
KAC_HOURS = range(5, 23)

LEVELS = {1: "원활", 2: "보통", 3: "혼잡", 4: "매우 혼잡"}
SECTIONS = ("체크인~신분확인", "신분확인~보안검색", "보안검색~탑승", "탑승~출발")
#: 한국공항공사 시각(`HH:MM`)에는 날짜가 없다. 이보다 더 앞선 시각은 어제로 본다.
CLOCK_SKEW = timedelta(minutes=10)
#: 받은 지 이보다 오래된 뒤에 온 같은 시각은, 다른 값이 바뀌었을 때만 새날의 값으로 본다. 밤에 쉬는 여섯 시간보다 길다.
SAME_CLOCK_GAP = timedelta(hours=12)
#: 이만큼 보이지 않은 출국장의 운영 시간은 잊는다. 없어진 출국장 때문에 쉬는 시간에도 부르지 않게 한다.
GATE_MEMORY = timedelta(days=7)


@dataclass(frozen=True)
class Part:
    """한 번의 호출로 받는 자료. `airports`는 그 호출이 맡는 공항이다."""

    key: str
    name: str
    source: str
    provider: str
    airports: tuple[str, ...]
    #: 앱이 스스로 지키는 하루 호출 수. 같은 번호를 쓰는 자료를 합쳐 센다.
    daily_limit: int


KAC_AIRPORTS = ("GMP", "PUS", "CJU", "CJJ", "TAE")
PARTS = (
    Part("congestion", "공항 혼잡도", "15159598", "한국공항공사", KAC_AIRPORTS, 4500),
    Part("process-time", "공항 소요시간", "15158950", "한국공항공사", KAC_AIRPORTS, 4500),
    Part("departure-wait-t1", "인천공항 출국장 대기(제1여객터미널)", "15148225", "인천국제공항공사", ("ICN",), 900),
    Part("departure-wait-t2", "인천공항 출국장 대기(제2여객터미널)", "15161098", "인천국제공항공사", ("ICN",), 900),
)
AIRPORTS = frozenset(code for part in PARTS for code in part.airports)
#: 응답에 싣지 않는 값. 다음 호출을 정할 때만 쓴다.
_PRIVATE = ("next_round_at", "next_call_at", "gate_hours", "gate_seen", "missing", "failing_since")


def _iso(value: datetime | None) -> str | None:
    return serialize_utc(value).isoformat() if value else None


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def observed_at(clock: str | None, received: datetime) -> datetime | None:
    """`HH:MM`을 받은 때에서 가장 가까운 지난 시각으로 본다. 읽을 수 없으면 비운다."""
    found = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", clock or "")
    if found is None:
        return None
    local = received.astimezone(SEOUL_TZ)
    at = local.replace(hour=int(found[1]), minute=int(found[2]), second=0, microsecond=0)
    return at - timedelta(days=1) if at > local + CLOCK_SKEW else at


def _basis(row: dict[str, Any], clock: str | None, saved: dict[str, Any], now: datetime) -> datetime | None:
    """`row`의 기준 시각. 원천이 멈춰 어제의 시각을 그대로 주면 먼저 붙인 날짜를 지킨다."""
    at = observed_at(clock, now)
    before = next((item for item in saved.get("items") or () if item["airport_code"] == row["airport_code"]), None)
    first = _time(before.get("observed_at")) if before else None
    if at is None or first is None or at <= first or (at - first) % timedelta(days=1):
        return at
    # 시각 글자가 같다. 이어서 받던 중이면 멈춘 값이다. 오래 받지 못한 뒤라면 다른 값이 바뀌었을 때만 새날로 본다.
    received = _time(before.get("collected_at") or saved.get("collected_at"))
    paused = received is not None and now - received > SAME_CLOCK_GAP
    return at if paused and any(before.get(name) != value for name, value in row.items()) else first


def gate_open(hours: str | None, at: datetime) -> bool:
    """출국장 운영 시간 안인가. 모르는 모양이면 연 것으로 본다."""
    found = re.fullmatch(r"(\d{2}):(\d{2})~(\d{2}):(\d{2})", (hours or "").replace(" ", ""))
    if found is None:
        return True
    start, end = int(found[1]) * 60 + int(found[2]), int(found[3]) * 60 + int(found[4])
    local = at.astimezone(SEOUL_TZ)
    now = local.hour * 60 + local.minute
    return start <= now < end if start < end else now >= start or now < end


def gate_name(gate_id: str) -> str:
    found = re.fullmatch(r"DG(\d)_([A-Z])", gate_id)
    if found is None:
        return gate_id
    side = {"W": "서쪽", "E": "동쪽"}.get(found[2], found[2])
    return f"{found[1]}번 출국장 {side}"


def due(part: Part, state: dict[str, Any], now: datetime) -> bool:
    """지금 부를 자료인가. 공항이 쉬는 시간과 신청이 필요한 자료는 거른다."""
    if (later := _time(state.get("next_call_at"))) and now < later:
        return False
    if part.airports != ("ICN",):
        return now.astimezone(SEOUL_TZ).hour in KAC_HOURS
    # 운영하지 않는 출국장은 응답에서 사라진다. 지금까지 본 운영 시간으로 모두 닫힌 때를 안다.
    return not resting(state, now)


def resting(state: dict[str, Any], at: datetime) -> bool:
    """운영 시간을 아는 출국장이 모두 닫힌 때인가. 아는 것이 없으면 모르므로 아니다."""
    hours = state.get("gate_hours") or {}
    return bool(hours) and not any(gate_open(value, at) for value in hours.values())


async def _airports(factory, part: Part, call) -> list[Any]:
    """다섯 공항의 행. 명세는 v1이 김포와 제주, v2가 나머지라고 적지만 실제로는 둘 다 다섯 공항을 준다.

    그래서 v1만 부르고, 빠진 공항이 있을 때만 v2로 채운다. v2가 실패해도 v1로 받은 공항은 쓴다.
    """
    rows = {row.airport_code: row for row in await call(operation="v1")}
    if not rows.keys() >= set(part.airports):
        try:
            await reserve_call(factory, part.source, part.daily_limit)
            rows = {row.airport_code: row for row in await call(operation="v2")} | rows
        except (KrairportError, DailyLimitReached) as error:
            if not rows:
                raise
            logger.warning("airport_departure %s v2 failed error=%s", part.key, type(error).__name__)
    return [rows[code] for code in part.airports if code in rows]


def _with_missing(part: Part, items: list[dict[str, Any]], saved: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """응답에 없는 공항은 직전 값과 그때 받은 시각을 그대로 둔다. 시간이 지나면 오래됨으로 보인다."""
    found = {item["airport_code"]: item for item in items}
    missing = [code for code in part.airports if code not in found]
    if missing and items:
        logger.warning("airport_departure %s airports missing=%s", part.key, ",".join(missing))
    for item in saved.get("items") or ():
        if item["airport_code"] in missing:
            found[item["airport_code"]] = {**item, "collected_at": item.get("collected_at") or saved.get("collected_at")}
    return [found[code] for code in part.airports if code in found], missing


def _dated(row: dict[str, Any], clock: str | None, saved: dict[str, Any], now: datetime) -> dict[str, Any]:
    return {**row, "observed_at": _iso(_basis(row, clock, saved, now))}


async def fetch(factory, client: KrairportClient, part: Part, now: datetime, saved: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """이번에 받은 행과, 다음 호출을 정할 때 쓸 값."""
    if part.airports == ("ICN",):
        # 닫힌 출국장은 행이 사라진다. 같은 출국장이 두 번 오면 나중 시각을 쓴다.
        latest: dict[str, Any] = {}
        for gate in await client.departure_gate_waits(terminal=part.key[-2:].upper()):
            known = latest.get(gate.gate_id)
            if known is None or (gate.observed_at and (not known.observed_at or gate.observed_at > known.observed_at)):
                latest[gate.gate_id] = gate
        gates = list(latest.values())
        items = [dict(
            airport_code="ICN", terminal=gate.terminal, gate_id=gate.gate_id, name=gate_name(gate.gate_id),
            wait_minutes=gate.wait_minutes, wait_over_limit=gate.wait_over_limit, queue_length=gate.queue_length,
            operating_hours=gate.operating_hours,
            # 활용가이드가 T1의 2번 출국장 동쪽을 스마트패스 전용으로 적는다.
            smart_pass_only=(gate.terminal, gate.gate_id) == ("T1", "DG2_E"),
            observed_at=_iso(gate.observed_at),
        ) for gate in gates]
        hours = {gate.gate_id: gate.operating_hours for gate in gates if gate.operating_hours}
        return items, {"gate_hours": hours, "gate_seen": dict.fromkeys(hours, _iso(now))}
    if part.key == "congestion":
        # 종합 단계는 원천 값 그대로다. 세 구간이 모두 원활인데 종합이 보통인 공항도 있다.
        levels = await _airports(factory, part, client.airport_congestion)
        return [_dated(dict(
            airport_code=row.airport_code, overall_level=row.overall_level, overall_label=LEVELS.get(row.overall_level),
            sections=[dict(name=name, level=level, label=LEVELS.get(level)) for name, level in zip(
                SECTIONS, (row.section1_level, row.section2_level, row.section3_level))],
        ), row.process_time, saved, now) for row in levels], {}
    times = await _airports(factory, part, client.airport_process_time)
    closed = bool(times) and all(row.operating is False for row in times)
    return [_dated(dict(
        airport_code=row.airport_code, operating=row.operating, total_seconds=row.total_seconds,
        sections=[dict(name=name, seconds=seconds) for name, seconds in zip(
            SECTIONS, (row.section1_seconds, row.section2_seconds, row.section3_seconds, row.section4_seconds))],
    ), row.process_time, saved, now) for row in times], {"next_call_at": _iso(now + CLOSED_RETRY)} if closed else {}


async def _lock(session) -> dict[str, dict[str, Any]]:
    """여러 프로세스가 같은 회차를 부르지 않게 잠그고 지금 값을 읽는다. 처음이면 빈 행을 만든다."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('kor_travel_transport:mobility'), hashtext(:dataset))"),
            {"dataset": DATASET})
    rows = {row.payload["provider_id"]: row.payload for row in await session.scalars(
        select(Record).where(Record.dataset == DATASET).execution_options(populate_existing=True))}
    if rows:
        return rows
    empty = [dict(provider_id=part.key, name=part.name, source=part.source, provider=part.provider,
                  status="not_collected", checked_at=None, collected_at=None, items=[]) for part in PARTS]
    await session.execute(insert(Record.__table__), [
        dict(dataset=DATASET, ordinal=index, collected_at=now_utc(), match_key=None,
             search_text=" ".join((row["name"], *PARTS[index].airports)), payload=row)
        for index, row in enumerate(empty)])
    return {row["provider_id"]: row for row in empty}


async def _write(session, part: Part, payload: dict[str, Any], at: datetime | None = None) -> None:
    values: dict[str, Any] = {"payload": payload} | ({"collected_at": at} if at else {})
    await session.execute(update(Record).where(
        Record.dataset == DATASET, Record.ordinal == PARTS.index(part)).values(**values))


async def claim(factory, now: datetime) -> dict[str, dict[str, Any]] | None:
    """이번 회차를 맡는다. 아직 때가 아니거나 다른 프로세스가 맡았으면 None이다."""
    async with factory.begin() as session:
        rows = await _lock(session)
        first = rows[PARTS[0].key]
        if (later := _time(first.get("next_round_at"))) and now < later:
            return None
        first = {**first, "next_round_at": _iso(now + INTERVAL)}
        await _write(session, PARTS[0], first)
        return {**rows, PARTS[0].key: first}


async def _save(factory, part: Part, now: datetime, changes: dict[str, Any]) -> None:
    async with factory.begin() as session:
        saved = (await _lock(session))[part.key]
        if (checked := _time(saved.get("checked_at"))) and checked > now:
            return  # 더 늦게 시작한 회차가 이미 썼다.
        if "gate_hours" in changes:
            seen = {**(saved.get("gate_seen") or {}), **changes["gate_seen"]}
            changes["gate_seen"] = {gate: at for gate, at in seen.items() if now - _time(at) <= GATE_MEMORY}
            hours = {**(saved.get("gate_hours") or {}), **changes["gate_hours"]}
            changes["gate_hours"] = {gate: value for gate, value in hours.items() if gate in changes["gate_seen"]}
        await _write(session, part, {**saved, "next_call_at": None, **changes, "checked_at": _iso(now)},
                     now if "collected_at" in changes else None)


async def _receive(factory, client: KrairportClient, part: Part, now: datetime, saved: dict[str, Any]) -> str:
    """자료 하나를 받아 저장한다. 실패하면 직전 값과 받은 시각을 그대로 둔다."""
    try:
        await reserve_call(factory, part.source, part.daily_limit)
        items, extra = await fetch(factory, client, part, now, saved)
        if not items and (part.airports != ("ICN",) or saved.get("gate_hours") and not resting(saved, now)):
            raise ValueError("열려 있어야 할 공항이나 출국장이 응답에 없습니다.")
        if part.airports != ("ICN",):
            items, extra["missing"] = _with_missing(part, items, saved)
        changes = dict(status="ok" if items else "closed", collected_at=_iso(now), items=items, **extra)
    except KrairportAuthError as error:
        if saved.get("collected_at"):
            # 받아 오던 자료가 거절됐다. 키가 만료됐거나 승인이 풀린 것이라 조용히 넘기지 않는다.
            logger.warning("airport_departure %s refused error=%s", part.key, type(error).__name__)
            changes = dict(status="failed")
        else:
            # 활용 신청 전에는 늘 이 답이다. 실패로 쌓지 않고 몇 시간 뒤에 다시 본다.
            changes = dict(status="application_required", next_call_at=_iso(now + APPLICATION_RETRY), failing_since=None)
    except Exception as error:  # noqa: BLE001 - 원문에 주소와 키가 있을 수 있어 종류만 남긴다.
        logger.warning("airport_departure %s failed error=%s", part.key, type(error).__name__)
        changes = dict(status="failed")
        if not saved.get("collected_at"):
            # 승인됐는데 처음부터 오류만 난다. 받은 적이 없어도 여기서부터 나이를 세어 경보가 울리게 한다.
            changes["failing_since"] = saved.get("failing_since") or _iso(now)
    await _save(factory, part, now, changes)
    return changes["status"]


async def poll(factory, key: str, *, now: datetime | None = None, client: KrairportClient | None = None) -> dict[str, str] | None:
    """때가 됐으면 한 회차를 받는다. 자료마다의 결과를 준다."""
    now = now or now_utc()
    rows = await claim(factory, now)
    if rows is None:
        return None
    parts = [part for part in PARTS if due(part, rows[part.key], now)]
    if not parts:
        return {}
    # SDK의 재시도는 끈다. 다음 회차가 5분 뒤라 하루 몫을 재시도에 쓰지 않는다.
    client = client or KrairportClient(key, key, timeout=15, retries=0, max_rps=2)
    async with client, asyncio.timeout(ROUND_SECONDS):
        return {part.key: await _receive(factory, client, part, now, rows[part.key]) for part in parts}


def _hide_keys(record: logging.LogRecord) -> bool:
    return "servicekey=" not in record.getMessage().lower()


async def keep_polling(factory, read_key: Callable[[], str | None]) -> None:
    """취소될 때까지 때가 된 회차를 받는다. 어떤 실패도 API로 올리지 않는다."""
    # httpx INFO에는 serviceKey가 든 주소가 남는다.
    logging.getLogger("httpx").addFilter(_hide_keys)
    try:
        while True:
            try:
                if key := (read_key() or "").strip():
                    await poll(factory, key)
            except Exception as error:  # noqa: BLE001 - 다음 회차가 이어서 받는다.
                logger.warning("airport_departure check failed %s", type(error).__name__)
            await asyncio.sleep(CHECK_SECONDS)
    finally:
        logging.getLogger("httpx").removeFilter(_hide_keys)


def _with_freshness(item: dict[str, Any], collected: str | None, now: datetime) -> dict[str, Any]:
    collected = item.get("collected_at") or collected
    at = _time(item.get("observed_at") or collected)
    # 지금보다 한참 앞선 시각은 원천의 시계가 틀린 것이라 믿지 않는다.
    return {**item, "collected_at": collected, "is_stale": at is None or not -CLOCK_SKEW <= now - at <= STALE_AFTER}


def view(payload: dict[str, Any], now: datetime) -> dict[str, Any]:
    """한 행을 밖에 보이는 모양으로 바꾼다. 값마다 기준 시각, 받은 시각, 오래됨을 함께 싣는다."""
    if payload["status"] != "application_required" and resting(payload, now):
        # 출국장이 모두 닫힌 시간에는 부르지 않는다. 닫기 전에 받은 대기 시간은 보이지 않는다.
        payload = {**payload, "status": "closed", "items": []}
    return {**{name: value for name, value in payload.items() if name not in _PRIVATE},
            "items": [_with_freshness(item, payload["collected_at"], now) for item in payload["items"]]}


async def airport_status(session, airport_code: str) -> dict[str, Any] | None:
    """공항 하나의 출발 상태. 아직 한 번도 돌지 않았으면 None이다."""
    now = now_utc()
    rows = {row["provider_id"]: view(row, now) for row in await session.scalars(
        select(Record.payload).where(Record.dataset == DATASET))}
    if not rows:
        return None
    mine = [part for part in PARTS if airport_code in part.airports]

    def items(kind: str) -> list[dict[str, Any]]:
        return [item for part in mine if part.key.startswith(kind)
                for item in rows[part.key]["items"] if item["airport_code"] == airport_code]

    airport = get_airport_or_none(airport_code)
    return dict(
        airport_code=airport_code, airport_name=airport.name_korean if airport else None, generated_at=now,
        congestion=next(iter(items("congestion")), None), process_time=next(iter(items("process-time")), None),
        departure_gates=items("departure-wait"),
        sources=[{name: rows[part.key][name] for name in ("name", "source", "provider", "status", "checked_at", "collected_at")}
                 for part in mine])


def age_seconds(part: Part, state: dict[str, Any], now: datetime) -> int | None:
    """마지막으로 받은 뒤 지난 초. 공항이 쉬거나 다시 묻기로 한 때를 기다린 시간은 빼고 한 회차 단위로 센다.

    받은 적이 없으면 처음 실패한 때부터 센다. 활용 신청 전이거나 아직 부르지 않았으면 None이다.
    """
    received = _time(state.get("collected_at") or state.get("failing_since"))
    if received is None:
        return None
    start = max(received, _time(state.get("next_call_at")) or received, now - timedelta(days=1))
    rounds = max(0, int((now - start) / INTERVAL))
    waited = sum(due(part, state, now - INTERVAL * step) for step in range(rounds))
    return int((waited * INTERVAL).total_seconds())


async def ages(session) -> dict[str, int]:
    """자료마다의 나이(초). 지표와 경보가 쓴다."""
    now = now_utc()
    rows = {row["provider_id"]: row for row in await session.scalars(select(Record.payload).where(Record.dataset == DATASET))}
    found = {part.key: age_seconds(part, rows[part.key], now) for part in PARTS if part.key in rows}
    return {key: age for key, age in found.items() if age is not None}


async def loop_state(session, enabled: bool) -> LoopState:
    """공용 수집 목록과 시간표가 읽는 지금 상태."""
    rows = list(await session.scalars(
        select(Record.payload).where(Record.dataset == DATASET).order_by(Record.ordinal)))
    calls = await session.scalar(select(text("coalesce(sum(calls), 0)")).select_from(ProviderDailyCalls).where(
        ProviderDailyCalls.day == now_utc().astimezone(SEOUL_TZ).date(),
        ProviderDailyCalls.operation.in_({part.source for part in PARTS})))
    checked = [at for row in rows if (at := _time(row["checked_at"]))]
    runs = []
    if checked:
        last = max(checked)
        states = [row["status"] for row in rows if _time(row["checked_at"]) == last]
        waiting = sum(row["status"] == "application_required" for row in rows)
        notes = [f"이용 신청이 필요한 자료 {waiting}개"] if waiting else []
        if missing := sorted({code for row in rows for code in row.get("missing") or ()}):
            notes.append(f"응답에 없어 직전 값을 둔 공항 {', '.join(missing)}")
        result = "failure" if "failed" in states else "skipped" if set(states) == {"application_required"} else "success"
        runs = [LoopRun(started_at=last, result=result,
                        note=". ".join(notes) or None)]
    return LoopState(enabled=enabled, next_run_at=_time(rows[0].get("next_round_at")) if enabled and rows else None,
                     calls_today=int(calls or 0), runs=runs)
