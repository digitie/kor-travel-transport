"""run 하나 = 프로세스 하나, 5분 수집 통합 job의 계약(DAGSTER-RUN-OVERHEAD-20261211).

- `app.dagster.runtime`(kortravelcommon 이관 후보)의 일반 계약: 단일 프로세스 executor, 독립 사슬의 실패 격리·실행 순서,
  run 요약 태그의 단조 상향.
- transport 배선: 모든 job이 단일 프로세스 executor이고, 5분 실시간 수집은 공항 → 고속도로 → 기준정보 본문 준비 순서로
  한 run에서 돌며 한쪽 실패가 다른 쪽을 막지 않는다.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dagster import (
    DagsterEventType, DagsterInstance, Failure, Field, ResourceDefinition, RetryPolicy, op, success_hook,
)

from app.core.config import Settings
from app.dagster import definitions as dagster_definitions
from app.dagster.runtime import (
    RETRY_WAIT_EXECUTOR, SINGLE_PROCESS_EXECUTOR, consolidated_job, escalate_run_tag, executor_for, single_process_job,
)

ORDER: list[str] = []


# 이름 순서(aa < mm < zz)가 기대 실행 순서(zz → mm → aa)와 반대가 되게 지었다 — 순서가 우선순위 태그에서 나오는지 본다.
@op(config_schema={"fail": Field(bool, default_value=False, is_required=False)})
def zz_head(context) -> str:
    ORDER.append("zz_head")
    if context.op_config["fail"]:
        raise Failure(description="zz failed", allow_retries=False)
    return "z"


@op
def aa_tail(_context, upstream: str) -> str:
    ORDER.append(f"aa_tail:{upstream}")
    return upstream + "!"


@op
def mm_head(_context) -> str:
    ORDER.append("mm_head")
    return "m"


@op
def relay(_context, upstream: str) -> str:
    ORDER.append(f"relay:{upstream}")
    return upstream + "+"


@op(name="relay_1")
def relay_named_like_an_alias(_context, upstream: str) -> str:
    ORDER.append(f"relay_1:{upstream}")
    return upstream + "#"


@op(retry_policy=RetryPolicy(max_retries=1, delay=60))
def waits_before_retry(_context) -> None:
    return None


def _started(result) -> list[str]:
    return [event.step_key for event in result.all_events if event.event_type == DagsterEventType.STEP_START]


def test_consolidated_job_runs_heads_in_declared_order_before_tails_in_one_process():
    ORDER.clear()
    combined = consolidated_job(name="combined", chains=[(zz_head, aa_tail), (mm_head,)], tags={"x": "1"})
    assert combined.executor_def is SINGLE_PROCESS_EXECUTOR
    assert combined.tags["x"] == "1"
    result = combined.execute_in_process()
    assert result.success
    # 첫 op들이 선언 순서대로 먼저, 꼬리는 그 뒤(꼬리가 다음 사슬의 수집을 늦추지 않는다). 이름 순서와 반대다.
    assert ORDER == ["zz_head", "mm_head", "aa_tail:z"]
    assert _started(result) == ["zz_head", "mm_head", "aa_tail"]
    # 선언 순서를 바꾸면 실행 순서도 바뀐다.
    ORDER.clear()
    swapped = consolidated_job(name="swapped", chains=[(mm_head,), (zz_head, aa_tail)])
    assert _started(swapped.execute_in_process()) == ["mm_head", "zz_head", "aa_tail"]


def test_consolidated_job_isolates_an_exception_in_one_chain():
    ORDER.clear()
    combined = consolidated_job(name="isolated", chains=[(zz_head, aa_tail), (mm_head,)])
    result = combined.execute_in_process(run_config={"ops": {"zz_head": {"config": {"fail": True}}}},
                                         raise_on_error=False)
    assert not result.success
    # 실패한 사슬의 꼬리만 건너뛰고 다른 사슬은 실행된다.
    assert ORDER == ["zz_head", "mm_head"]
    assert _started(result) == ["zz_head", "mm_head"]
    assert result.output_for_node("mm_head") == "m"


def test_consolidated_job_aliases_repeated_ops_without_colliding_with_other_names():
    ORDER.clear()
    # 같은 op가 한 사슬에 세 번 + 다른 op가 이미 `relay_1`이라는 이름을 쓴다.
    combined = consolidated_job(name="repeated", chains=[(zz_head, relay, relay, relay), (mm_head, relay_named_like_an_alias)])
    assert set(combined.graph.node_names()) == {"zz_head", "relay", "relay_2", "relay_3", "mm_head", "relay_1"}
    assert combined.execute_in_process().success
    assert ORDER[:2] == ["zz_head", "mm_head"]
    assert sorted(ORDER[2:]) == ["relay:z", "relay:z+", "relay:z++", "relay_1:m"]
    assert ORDER.index("relay:z") < ORDER.index("relay:z+") < ORDER.index("relay:z++")


def test_consolidated_job_passes_other_job_arguments_through():
    hook_calls: list[str] = []

    @success_hook
    def record(context) -> None:
        hook_calls.append(context.op.name)

    combined = consolidated_job(
        name="passthrough", chains=[(mm_head,)], resource_defs={"marker": ResourceDefinition.hardcoded_resource(1)},
        hooks={record}, op_retry_policy=RetryPolicy(max_retries=2),
    )
    assert "marker" in combined.resource_defs
    assert combined.op_retry_policy.max_retries == 2
    assert combined.execute_in_process().success
    assert hook_calls == ["mm_head"]
    with pytest.raises(TypeError):
        consolidated_job(name="bad", chains=[(mm_head,)], executor_def=SINGLE_PROCESS_EXECUTOR)


def test_ops_that_wait_before_retry_keep_an_interruptible_executor():
    # in-process executor의 재시도 대기는 막힌 sleep이라 그동안 종료 요청을 못 본다(2026-12-11 적대 리뷰 재현).
    assert executor_for(mm_head) is SINGLE_PROCESS_EXECUTOR
    assert executor_for(mm_head, waits_before_retry) is RETRY_WAIT_EXECUTOR
    assert consolidated_job(name="waits", chains=[(waits_before_retry,)]).executor_def is RETRY_WAIT_EXECUTOR


@pytest.mark.parametrize("chains", [[], [()]])
def test_consolidated_job_rejects_empty_chains(chains):
    with pytest.raises(ValueError):
        consolidated_job(name="empty", chains=chains)


def test_single_process_job_fixes_the_executor():
    @single_process_job(name="single")
    def single() -> None:
        mm_head()

    assert single.executor_def is SINGLE_PROCESS_EXECUTOR
    with pytest.raises(TypeError):
        single_process_job(name="other", executor_def=SINGLE_PROCESS_EXECUTOR)


class _Instance:
    def __init__(self, tags=None, fail=False):
        self.tags = dict(tags or {})
        self.fail = fail

    def get_run_by_id(self, _run_id):
        if self.fail:
            raise ConnectionError("metadata offline")
        return SimpleNamespace(tags=dict(self.tags))

    def add_run_tags(self, _run_id, tags):
        self.tags.update(tags)


RANKS = {"success": 0, "deferred": 1, "partial": 2}


@pytest.mark.parametrize(("previous", "value", "expected", "changed"), [
    (None, "deferred", "deferred", True),
    ("deferred", "partial", "partial", True),
    ("partial", "deferred", "partial", False),  # 나중 op가 앞 op의 더 나쁜 결과를 덮지 않는다
    ("partial", "partial", "partial", False),
    (None, "unknown", None, False),
])
def test_escalate_run_tag_only_moves_to_a_worse_value(previous, value, expected, changed):
    instance = _Instance({"k": previous} if previous else {})
    context = SimpleNamespace(instance=instance, run_id="r", log=SimpleNamespace(warning=lambda _m: None))
    assert escalate_run_tag(context, "k", value, RANKS) is changed
    assert instance.tags.get("k") == expected


def test_escalate_run_tag_failure_only_warns():
    messages: list[str] = []
    context = SimpleNamespace(instance=_Instance(fail=True), run_id="r", log=SimpleNamespace(warning=messages.append))
    assert escalate_run_tag(context, "k", "partial", RANKS, deferred_warning="DEFERRED") is False
    assert messages == ["DEFERRED"]


# ---------------------------------------------------------------------------
# transport 배선


def test_every_transport_job_runs_in_one_process_unless_it_waits_before_retry():
    jobs = [job for job in dagster_definitions.definitions.jobs if not job.name.startswith("address_refresh")]
    assert jobs
    waiting = {job.name for job in jobs
               if any(node.definition.retry_policy is not None and node.definition.retry_policy.delay
                      for node in job.graph.nodes)}
    assert waiting == {"fuel_collection_job", "rest_area_fuel_price_collection_job"}
    for job in jobs:
        expected = RETRY_WAIT_EXECUTOR if job.name in waiting else SINGLE_PROCESS_EXECUTOR
        assert job.executor_def is expected, job.name


def test_five_minute_collections_are_one_job_and_one_schedule():
    names = {job.name for job in dagster_definitions.definitions.jobs}
    assert dagster_definitions.REALTIME_COLLECTION_JOB in names
    assert not names & {"airport_collection_job", "highway_collection_job"}
    five_minute = [schedule for schedule in dagster_definitions.definitions.schedules
                   if schedule.cron_schedule.split()[0].count(",") >= 11 or "/5" in schedule.cron_schedule.split()[0]]
    assert [schedule.job.name for schedule in five_minute] == [dagster_definitions.REALTIME_COLLECTION_JOB]
    graph = dagster_definitions.realtime_collection_job.graph
    assert set(graph.node_names()) == {*dagster_definitions.REALTIME_AIRPORT_OPS, *dagster_definitions.REALTIME_HIGHWAY_OPS}
    # 두 원천의 회수 sensor 판정은 같은 schedule을 본다.
    assert set(dagster_definitions._TRIGGER_SCHEDULES.values()) == {"realtime_collection_job_schedule"}


def _realtime_settings() -> Settings:
    return Settings(database_url="sqlite+aiosqlite:///unused.sqlite3", scheduler_mode="dagster",
                    transport_map_current_enabled=False)


@pytest.mark.parametrize("failing", ["dagster_airport", "dagster_highway"])
def test_realtime_job_runs_highway_then_airport_and_isolates_a_failed_source(monkeypatch, failing):
    calls: list[str] = []

    async def fake_run_with_session(_settings, _action, *args, **kwargs):
        trigger = kwargs.get("trigger")
        calls.append(trigger)
        if trigger == failing:
            return {"status": "failed", "collection_run_id": 1, "errors": ["boom"]}
        return {"status": "success", "collection_run_id": 1}

    settings = _realtime_settings()
    monkeypatch.setattr(dagster_definitions, "_settings", lambda: settings)
    monkeypatch.setattr(dagster_definitions, "get_settings", lambda: settings)
    monkeypatch.setattr(dagster_definitions, "_run_with_session", fake_run_with_session)
    with DagsterInstance.ephemeral() as instance:
        result = dagster_definitions.realtime_collection_job.execute_in_process(instance=instance, raise_on_error=False)
    assert not result.success
    # 실패와 무관하게 두 원천 모두 시도한다(고속도로 → 공항).
    assert calls == ["dagster_highway", "dagster_airport"]
    failed = [event.step_key for event in result.all_events if event.event_type == DagsterEventType.STEP_FAILURE]
    started = _started(result)
    if failing == "dagster_airport":
        assert failed == ["collect_airport_parking"]
        assert started == ["collect_highway_transport", "collect_airport_parking"]  # 공항 꼬리(준비)만 건너뛴다
    else:
        assert failed == ["collect_highway_transport"]
        assert started == ["collect_highway_transport", "collect_airport_parking", "prepare_reference_exports"]


def test_realtime_ops_use_their_own_runtime_caps(monkeypatch):
    caps: dict[str, int] = {}

    async def fake_run_with_session(_settings, _action, *args, max_runtime_seconds=None, **kwargs):
        caps.setdefault(kwargs.get("trigger") or "prepare", max_runtime_seconds)
        return {"status": "success", "collection_run_id": 1}

    settings = _realtime_settings()
    monkeypatch.setattr(dagster_definitions, "_settings", lambda: settings)
    monkeypatch.setattr(dagster_definitions, "get_settings", lambda: settings)
    monkeypatch.setattr(dagster_definitions, "_run_with_session", fake_run_with_session)
    assert dagster_definitions.realtime_collection_job.execute_in_process().success
    assert caps == {"dagster_airport": dagster_definitions.OP_MAX_RUNTIME_SECONDS["collect_airport_parking"],
                    "dagster_highway": dagster_definitions.OP_MAX_RUNTIME_SECONDS["collect_highway_transport"]}


@pytest.mark.parametrize("name", ["realtime_collection_job", "rest_area_reference_collection_job"])
def test_in_process_run_worker_crash_is_retried_once(name, monkeypatch):
    """in-process run worker가 죽은 경로(OOM SIGKILL): code-server `_check_for_orphaned_runs`가 엔진 event를 남기고
    `report_run_failed`로 끝낸다. step 자식 프로세스가 없어도 infra 재시도 sensor가 그 run을 한 번 다시 띄운다."""
    import kortravelcommon.dagster as common_dagster
    from dagster import DagsterEvent, DagsterRunStatus, build_sensor_context

    from test_common_recovery_adoption import origin

    monkeypatch.setattr(common_dagster, "FAILURE_SETTLE_SECONDS", 0)
    job = dagster_definitions.definitions.get_job_def(name)
    sensor = dagster_definitions.definitions.get_sensor_def("transport_infra_retry_" + name)
    with DagsterInstance.local_temp() as instance:
        run = instance.create_run_for_job(job, status=DagsterRunStatus.STARTED, tags=job.tags,
                                          remote_job_origin=origin(name))
        instance.report_dagster_event(DagsterEvent(event_type_value=DagsterEventType.RUN_START.value, job_name=name),
                                      run.run_id)
        instance.report_dagster_event(DagsterEvent(event_type_value=DagsterEventType.STEP_START.value, job_name=name,
                                                   step_key=job.graph.node_names()[0]), run.run_id)
        instance.report_engine_event(f"Run execution process for {run.run_id} unexpectedly exited with code -9", run)
        instance.report_run_failed(instance.get_run_by_id(run.run_id))
        result = sensor.evaluate_tick(build_sensor_context(instance=instance))
        assert len(result.run_requests) == 1
