"""run 하나 = 프로세스 하나, 5분 수집 통합 job의 계약(DAGSTER-RUN-OVERHEAD-20261211).

- `app.dagster.runtime`(kortravelcommon 이관 후보)의 일반 계약: 단일 프로세스 executor, 독립 사슬의 실패 격리·실행 순서,
  run 요약 태그의 단조 상향.
- transport 배선: 모든 job이 단일 프로세스 executor이고, 5분 실시간 수집은 공항 → 고속도로 → 기준정보 본문 준비 순서로
  한 run에서 돌며 한쪽 실패가 다른 쪽을 막지 않는다.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dagster import DagsterEventType, DagsterInstance, Failure, Field, op

from app.core.config import Settings
from app.dagster import definitions as dagster_definitions
from app.dagster.runtime import SINGLE_PROCESS_EXECUTOR, consolidated_job, escalate_run_tag, single_process_job

ORDER: list[str] = []


@op(config_schema={"fail": Field(bool, default_value=False, is_required=False)})
def head_a(context) -> str:
    ORDER.append("head_a")
    if context.op_config["fail"]:
        raise Failure(description="a failed", allow_retries=False)
    return "a"


@op
def tail_a(_context, upstream: str) -> str:
    ORDER.append(f"tail_a:{upstream}")
    return upstream + "!"


@op
def head_b(_context) -> str:
    ORDER.append("head_b")
    return "b"


@op
def shared_tail(_context, upstream: str) -> None:
    ORDER.append(f"shared_tail:{upstream}")


def _started(result) -> list[str]:
    return [event.step_key for event in result.all_events if event.event_type == DagsterEventType.STEP_START]


def test_consolidated_job_runs_heads_in_declared_order_before_tails_in_one_process():
    ORDER.clear()
    combined = consolidated_job(name="combined", chains=[(head_a, tail_a), (head_b,)], tags={"x": "1"})
    assert combined.executor_def is SINGLE_PROCESS_EXECUTOR
    assert combined.tags["x"] == "1"
    result = combined.execute_in_process()
    assert result.success
    # 첫 op들이 선언 순서대로 먼저, 꼬리는 그 뒤(꼬리가 다음 사슬의 수집을 늦추지 않는다).
    assert ORDER == ["head_a", "head_b", "tail_a:a"]
    assert _started(result) == ["head_a", "head_b", "tail_a"]


def test_consolidated_job_isolates_a_failed_chain():
    ORDER.clear()
    combined = consolidated_job(name="isolated", chains=[(head_a, tail_a), (head_b,)])
    result = combined.execute_in_process(run_config={"ops": {"head_a": {"config": {"fail": True}}}},
                                         raise_on_error=False)
    assert not result.success
    # 실패한 사슬의 꼬리만 건너뛰고 다른 사슬은 실행된다.
    assert ORDER == ["head_a", "head_b"]
    assert _started(result) == ["head_a", "head_b"]
    assert result.output_for_node("head_b") == "b"


def test_consolidated_job_aliases_an_op_shared_by_two_chains():
    ORDER.clear()
    combined = consolidated_job(name="shared", chains=[(head_a, shared_tail), (head_b, shared_tail)])
    assert combined.execute_in_process().success
    assert sorted(ORDER[2:]) == ["shared_tail:a", "shared_tail:b"]
    assert set(combined.graph.node_names()) == {"head_a", "head_b", "shared_tail", "shared_tail_1"}


@pytest.mark.parametrize("chains", [[], [()]])
def test_consolidated_job_rejects_empty_chains(chains):
    with pytest.raises(ValueError):
        consolidated_job(name="empty", chains=chains)


def test_single_process_job_fixes_the_executor():
    @single_process_job(name="single")
    def single() -> None:
        head_b()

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


def test_every_transport_job_runs_in_one_process():
    jobs = list(dagster_definitions.definitions.jobs)
    assert jobs
    transport = [job for job in jobs if not job.name.startswith("address_refresh")]
    assert {job.executor_def.name for job in transport} == {"in_process"}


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
def test_realtime_job_runs_airport_then_highway_and_isolates_a_failed_source(monkeypatch, failing):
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
    # 실패와 무관하게 두 원천 모두 시도한다(공항 → 고속도로).
    assert calls == ["dagster_airport", "dagster_highway"]
    failed = [event.step_key for event in result.all_events if event.event_type == DagsterEventType.STEP_FAILURE]
    started = _started(result)
    if failing == "dagster_airport":
        assert failed == ["collect_airport_parking"]
        assert started == ["collect_airport_parking", "collect_highway_transport"]  # 공항 꼬리(준비)만 건너뛴다
    else:
        assert failed == ["collect_highway_transport"]
        assert started == ["collect_airport_parking", "collect_highway_transport", "prepare_reference_exports"]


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
