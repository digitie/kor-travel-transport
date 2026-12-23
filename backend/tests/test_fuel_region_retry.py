"""지역 목록이 모자라 실패한 유가 회차의 재시도 시각(소유자 승인 2026-12-23, ADR-013 개정).

정기 회차(KST 00·08·16시)는 그대로 두고 15분, 1시간 15분, 3시간 15분 뒤에 다시 시도한다. 정상으로 끝난 회차 뒤에는 run도 띄우지 않는다.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import takewhile
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from dagster import DagsterInstance, DagsterRunStatus, build_schedule_context
from dagster._core.remote_origin import GrpcServerCodeLocationOrigin, RemoteJobOrigin, RemoteRepositoryOrigin
from dagster._utils.schedules import schedule_execution_time_iterator
from opinet import OpinetIncompleteRegionsError

from app.dagster import definitions as dagster_definitions
from app.db.session import create_engine_and_session_factory, init_database
from app.services import transport_collection
from app.services.collection_catalog import FUEL_CRON
from app.services.transport_collection import (
    OPINET_REGIONS_INCOMPLETE_MARKER,
    TransportCollectionService,
)
from test_transport_collection import FakeTransportProvider, build_settings

KST = ZoneInfo("Asia/Seoul")
EIGHT = datetime(2026, 12, 23, 8, tzinfo=KST)
RETRIES = [EIGHT + offset for offset in (
    timedelta(minutes=15), timedelta(hours=1, minutes=15), timedelta(hours=3, minutes=15))]
INCOMPLETE = str(OpinetIncompleteRegionsError(level="sido", found=9, expected=16))
SCHEDULE = dagster_definitions.definitions.get_schedule_def("fuel_collection_job_schedule")


@pytest.fixture(scope="module", autouse=True)
def _instance():
    """저장소를 만드는 데 몇 초가 걸려 한 번만 만든다. 시험은 남긴 run을 스스로 끝낸다."""
    with DagsterInstance.local_temp() as instance:
        yield _shared.setdefault("instance", instance)
    _shared.clear()


_shared: dict[str, DagsterInstance] = {}


def _ticks(start: datetime, days: int) -> list[datetime]:
    return list(takewhile(lambda tick: tick < start + timedelta(days=days), schedule_execution_time_iterator(
        start.timestamp(), SCHEDULE.cron_schedule, SCHEDULE.execution_timezone)))


def _state(started: datetime, *, error: str | None = None, success: datetime | None = None, due: datetime | None = None,
           updated: datetime | None = None):
    return SimpleNamespace(last_started_at=started, last_error=error, last_success_at=success,
                           updated_at=updated or started + timedelta(seconds=35),
                           next_due_at=due or started + timedelta(hours=7, minutes=45))


def _active_run(status: DagsterRunStatus):
    job = SCHEDULE.job
    origin = RemoteJobOrigin(RemoteRepositoryOrigin(GrpcServerCodeLocationOrigin(
        host="localhost", port=14005, location_name="kor-travel-transport"), "__repository__"), job.name)
    return _shared["instance"].create_run_for_job(job, status=status, tags=job.tags, remote_job_origin=origin)


def _evaluate(monkeypatch, tick: datetime, state=None, *, now: datetime | None = None, enabled: bool = True,
              active: DagsterRunStatus | None = None):
    """(run 요청 또는 None, 상태 조회 횟수)."""
    reads = []

    async def read():
        reads.append(tick)
        if isinstance(state, BaseException):
            raise state
        return state

    monkeypatch.setattr(dagster_definitions, "_fuel_retry_state", read)
    monkeypatch.setattr(dagster_definitions, "_base_settings", lambda: SimpleNamespace(
        transport_collection_enabled=enabled, opinet_browser_enabled=enabled))
    monkeypatch.setattr(dagster_definitions, "now_utc", lambda: now or tick + timedelta(seconds=5))
    instance, run = _shared["instance"], None if active is None else _active_run(active)
    try:
        result = SCHEDULE.evaluate_tick(build_schedule_context(instance=instance, scheduled_execution_time=tick))
    finally:
        if run is not None:
            instance.report_run_failed(run)
    requests = result.run_requests or []
    assert len(requests) <= 1
    return (requests[0] if requests else None), len(reads)


def test_calendar_is_three_regular_runs_and_three_retries_for_each():
    ticks = _ticks(datetime(2026, 12, 31, tzinfo=KST), 3)
    regular = [tick for tick in ticks if dagster_definitions._fuel_regular_tick(tick) == tick]
    assert [(tick.hour, tick.minute) for tick in regular] == [(0, 0), (8, 0), (16, 0)] * 3
    by_regular = {tick: [other - tick for other in ticks
                         if other != tick and dagster_definitions._fuel_regular_tick(other) == tick] for tick in regular}
    assert set(map(tuple, by_regular.values())) == {dagster_definitions.FUEL_RETRY_OFFSETS}
    assert dagster_definitions.FUEL_RETRY_OFFSETS == tuple(tick - EIGHT for tick in RETRIES)


def test_last_retry_ends_before_the_next_regular_tick():
    latest = (dagster_definitions.FUEL_RETRY_OFFSETS[-1] + dagster_definitions.FUEL_RETRY_MAX_LATENESS
              + timedelta(seconds=dagster_definitions.MAX_RUNTIME_SECONDS))
    assert latest < timedelta(hours=8)


def test_regular_tick_always_runs_without_reading_the_state(monkeypatch):
    for hour in (0, 8, 16):
        request, reads = _evaluate(monkeypatch, EIGHT.replace(hour=hour), RuntimeError("DB"))
        assert request is not None and reads == 0
        assert dagster_definitions.FUEL_RETRY_TAG not in request.tags


def test_ticks_that_are_neither_regular_nor_retry_do_nothing(monkeypatch):
    extra = [tick for tick in _ticks(EIGHT.replace(hour=0), 1) if dagster_definitions._fuel_regular_tick(tick) is None]
    assert [tick.hour for tick in extra] == [1, 3, 9, 11, 17, 19]
    for tick in extra:
        assert _evaluate(monkeypatch, tick, None) == (None, 0)


@pytest.mark.parametrize("tick", RETRIES)
def test_retry_runs_only_after_an_incomplete_region_failure(monkeypatch, tick):
    earlier = EIGHT - timedelta(hours=6)
    request, _ = _evaluate(monkeypatch, tick, _state(EIGHT, error=f"OpinetIncompleteRegionsError: {INCOMPLETE}", success=earlier))
    assert request.tags[dagster_definitions.FUEL_RETRY_TAG] == EIGHT.isoformat()
    for state in (
        _state(EIGHT, success=EIGHT + timedelta(minutes=10)),  # 정상으로 끝난 회차
        _state(EIGHT + timedelta(minutes=16), success=EIGHT + timedelta(minutes=17)),  # 재시도가 성공한 회차
        _state(EIGHT, error="Opinet browser action failed: cause=TimeoutError", success=earlier),
        _state(EIGHT, error="Opinet browser response rate limited: HTTP 429", success=earlier),
        _state(EIGHT, success=earlier),  # 결과를 잃은 시도
        # 앞 회차의 오류 문장이 남은 채 가격을 받다가 강제 종료된 시도. 시작은 시각만 바꾼다.
        _state(EIGHT, error=INCOMPLETE, success=earlier, updated=EIGHT + timedelta(milliseconds=20)),
    ):
        assert _evaluate(monkeypatch, tick, state) == (None, 1)


def test_success_after_the_failure_stops_the_retries(monkeypatch):
    """오류 문장이 남아 있어도 마지막 성공이 마지막 시작보다 뒤면 실패로 보지 않는다."""
    state = _state(EIGHT, error=INCOMPLETE, success=EIGHT + timedelta(minutes=10))
    assert _evaluate(monkeypatch, RETRIES[0], state)[0] is None


@pytest.mark.parametrize("tick", RETRIES)
def test_missed_regular_tick_is_started_at_the_next_retry_time(monkeypatch, tick):
    """Dagster는 밀린 tick 가운데 마지막 하나만 평가한다. 08시에 멈춰 있었으면 재시도 시각이 그 회차를 시작한다."""
    midnight = EIGHT - timedelta(hours=8)
    previous = _state(midnight + timedelta(seconds=20), success=midnight + timedelta(hours=2))
    assert _evaluate(monkeypatch, tick, previous)[0] is not None
    assert _evaluate(monkeypatch, tick, None)[0] is not None
    # 08시 직전에 사람이 돌린 수집은 예정 시각이 남아 있다. 서비스가 건너뛸 run을 띄우지 않는다.
    manual = _state(EIGHT - timedelta(minutes=10), success=EIGHT - timedelta(minutes=1))
    assert _evaluate(monkeypatch, tick, manual)[0] is None


def test_retry_is_skipped_when_late_disabled_or_already_running(monkeypatch):
    failed = _state(EIGHT, error=INCOMPLETE)
    tick = RETRIES[-1]
    late = dagster_definitions.FUEL_RETRY_MAX_LATENESS
    assert _evaluate(monkeypatch, tick, failed, now=tick + late)[0] is not None
    assert _evaluate(monkeypatch, tick, failed, now=tick + late + timedelta(seconds=1)) == (None, 0)
    assert _evaluate(monkeypatch, tick, failed, enabled=False) == (None, 0)
    for status in (DagsterRunStatus.QUEUED, DagsterRunStatus.STARTED):
        assert _evaluate(monkeypatch, tick, failed, active=status) == (None, 0)


def test_unreadable_state_fails_the_tick_without_the_connection_string(monkeypatch):
    with pytest.raises(Exception) as caught:
        _evaluate(monkeypatch, RETRIES[0], OSError("postgresql://user:secret@db/transport"))
    chain, error = [], caught.value
    while error is not None:
        chain.append(str(error))
        error = error.__cause__
    assert any("유가 재시도 조건을 확인하지 못했습니다: OSError" in text for text in chain)
    assert not any("secret" in text for text in chain)


def test_retry_tag_makes_the_op_ask_the_service_for_a_retry():
    def requested(tags):
        return dagster_definitions._fuel_retry_requested(SimpleNamespace(retry_number=0, run=SimpleNamespace(tags=tags)))

    assert requested({dagster_definitions.FUEL_RETRY_TAG: EIGHT.isoformat()}) is True
    assert requested({"dagster/schedule_name": SCHEDULE.name}) is False


def _simulate(tmp_path: Path, monkeypatch, *, days: int, fails, down=(), seconds_per_run: int = 7200) -> list[tuple[datetime, datetime, bool]]:
    """실제 cron·상태 행·서비스로 08시부터 돌린 오피넷 접속 [(시작, 끝, 가격까지 받았는가)].

    `fails(순번)`이 참인 접속은 지역 목록에서 끝난다. `down`은 daemon이 멈춘 구간이다 — 그동안 밀린 tick은 Dagster처럼 마지막 하나만
    돌아온 시각에 평가한다. 도는 run이 있으면 실제 run 기록을 남겨 schedule이 스스로 합치게 한다.
    """
    settings = build_settings(tmp_path)
    settings.scheduler_mode = "dagster"
    settings.transport_collection_enabled = settings.opinet_browser_enabled = True
    provider = FakeTransportProvider()
    provider.next_fuel_interval = lambda: timedelta(hours=8)
    real_collect = provider.collect_fuel
    clock = {"now": EIGHT.astimezone(timezone.utc)}
    visits: list[tuple[datetime, datetime, bool]] = []

    async def collect_fuel():
        started, incomplete = clock["now"], fails(len(visits))
        clock["now"] += timedelta(seconds=35 if incomplete else seconds_per_run)
        visits.append((started, clock["now"], not incomplete))
        if incomplete:
            raise OpinetIncompleteRegionsError(level="sido", found=9, expected=16)
        provider.observed_at = clock["now"]
        return await real_collect()

    provider.collect_fuel = collect_fuel
    monkeypatch.setattr(transport_collection, "now_utc", lambda: clock["now"])
    monkeypatch.setattr(dagster_definitions, "now_utc", lambda: clock["now"])
    monkeypatch.setattr(dagster_definitions, "_base_settings", lambda: settings)

    async def database(action):
        engine, factory = create_engine_and_session_factory(settings.database_url)
        try:
            return await action(engine, factory)
        finally:
            await engine.dispose()

    async def collect(engine, factory, tags):
        missed = tags.get(dagster_definitions.FUEL_RETRY_TAG)
        service = TransportCollectionService(settings, provider)
        async with factory() as session:
            await service.collect(session, trigger="dagster_fuel", scope="fuel", retry_failed_fuel=missed is not None,
                                  scheduled_at=datetime.fromisoformat(missed) if missed else None)
        await service.close()

    asyncio.run(database(lambda engine, factory: init_database(engine)))
    due: dict[datetime, datetime] = {}  # 평가 시각 → 그때 평가할 tick(밀렸으면 마지막 하나)
    for tick in _ticks(EIGHT, days):
        due[next((end for start, end in down if start <= tick < end), tick)] = tick
    running = None  # (run, 끝나는 시각)
    instance = _shared["instance"]
    for at, tick in due.items():
        if running is not None and running[1] <= at:
            instance.report_run_failed(running[0])
            running = None
        clock["now"] = (at + timedelta(seconds=20)).astimezone(timezone.utc)  # 운영의 now_utc()처럼 UTC로 준다
        result = SCHEDULE.evaluate_tick(build_schedule_context(instance=instance, scheduled_execution_time=tick))
        for request in result.run_requests or []:
            assert running is None, "도는 수집이 있는데 새 run을 띄웠다"
            asyncio.run(database(lambda engine, factory: collect(engine, factory, request.tags)))
            running = (_active_run(DagsterRunStatus.STARTED), clock["now"])
    if running is not None:
        instance.report_run_failed(running[0])
    return visits


def _check_limits(visits) -> None:
    """어떤 경우에도 지키는 것: 수집끼리 겹치지 않고, 전국 가격 수집은 정기 회차마다 한 번, KST 하루 3회까지다."""
    assert all(end <= start for (_, end, _), (start, _, _) in zip(visits, visits[1:]))
    prices = [start.astimezone(KST) for start, _, full in visits if full]
    assert max(Counter(start.date() for start in prices).values(), default=0) <= 3
    assert max(Counter((start.date(), start.hour // 8) for start in prices).values(), default=0) <= 1


@pytest.mark.parametrize(("failures", "calls"), [(0, [0]), (1, [0, 1]), (3, [0, 1, 2, 3]), (9, [0, 1, 2, 3])])
def test_provider_calls_over_one_regular_period(tmp_path: Path, monkeypatch, failures, calls):
    """정상 회차 뒤 접속은 0회, 계속 실패하면 네 번이고, 16시 회차는 그대로 돈다."""
    visits = _simulate(tmp_path, monkeypatch, days=1, fails=lambda index: index < failures)
    _check_limits(visits)
    first_period = [start.replace(second=0) for start, _, _ in visits if start < EIGHT + timedelta(hours=8)]
    assert first_period == [[EIGHT, *RETRIES][index] for index in calls]
    assert EIGHT + timedelta(hours=8) in [start.replace(second=0) for start, _, _ in visits]


@pytest.mark.parametrize("back", [
    timedelta(minutes=5), timedelta(minutes=20), timedelta(hours=1, minutes=5), timedelta(hours=3, minutes=20),
    timedelta(hours=7, minutes=50),
])
def test_missed_regular_collection_never_exceeds_the_limits(tmp_path: Path, monkeypatch, back):
    """다음 날 08시에 daemon이 멈췄다 돌아와도 하루 3회와 겹침 금지를 지키고, 그 회차를 되도록 살린다. 수집은 상한(3.5시간)까지 걸린다."""
    morning = EIGHT + timedelta(days=1)
    visits = _simulate(tmp_path, monkeypatch, days=2, fails=lambda index: False, seconds_per_run=12_600,
                       down=[(morning - timedelta(minutes=2), morning + back)])
    _check_limits(visits)
    caught_up = [start for start, _, _ in visits if morning <= start < morning + timedelta(hours=8)]
    # 마지막 재시도 시각 30분 뒤까지 돌아오면 그 회차를 받는다. 더 늦으면 다음 정기 회차에 맡긴다.
    assert len(caught_up) == (1 if back <= timedelta(hours=3, minutes=45) else 0)
    # 늦게 시작했어도 다음 회차는 곧바로 정기 시각으로 돌아온다(예정을 놓친 정기 시각에서 잰다).
    following = [start.replace(second=0) for start, _, _ in visits if start >= morning + timedelta(hours=8)]
    assert following == [morning + timedelta(hours=8), morning + timedelta(hours=16)]


def test_limits_hold_when_failures_and_outages_mix(tmp_path: Path, monkeypatch):
    """실패와 멈춤이 섞인 이틀. 실패한 접속은 가격을 받지 않으므로 하루 3회에 들지 않는다."""
    down = [(EIGHT + timedelta(hours=hours), EIGHT + timedelta(hours=hours + length)) for hours, length in (
        (7.9, 1.4), (23.9, 0.5), (32.2, 1.2))]
    visits = _simulate(tmp_path, monkeypatch, days=2, fails=lambda index: index % 3 != 2, down=down, seconds_per_run=12_600)
    _check_limits(visits)
    assert any(full for _, _, full in visits) and any(not full for _, _, full in visits)


@pytest.mark.parametrize(("tag", "now", "used"), [
    (EIGHT, EIGHT + timedelta(hours=3, minutes=15), True),
    (EIGHT, EIGHT + timedelta(hours=7, minutes=44), True),
    (EIGHT, EIGHT + timedelta(hours=7, minutes=45), False),  # 대기열에서 기다리다 다음 정기 시각 직전에 시작했다
    (EIGHT, EIGHT + timedelta(hours=8), False),  # 관리자가 지난 회차의 run을 다시 실행하면 태그가 복사된다
    (None, EIGHT, False),
])
def test_only_the_current_period_tick_becomes_the_reservation_base(monkeypatch, tag, now, used):
    monkeypatch.setattr(dagster_definitions, "now_utc", lambda: now)
    tags = {} if tag is None else {dagster_definitions.FUEL_RETRY_TAG: tag.isoformat()}
    context = SimpleNamespace(run=SimpleNamespace(tags=tags))
    assert dagster_definitions._fuel_missed_tick(context) == (tag if used else None)


def test_marker_matches_the_provider_message():
    assert OPINET_REGIONS_INCOMPLETE_MARKER in INCOMPLETE


def test_admin_screen_describes_the_same_cron():
    source = (Path(__file__).resolve().parents[2]
              / "packages/kor-travel-transport-admin/frontend/lib/dagster.ts").read_text(encoding="utf-8")
    assert f'const FUEL_CRON = "{FUEL_CRON}";' in source
