"""Transport 브리지의 명명 operation과 실제 PostgreSQL 콜백을 검증한다."""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import pytest_asyncio
from kortravelcommon.ops.dagster_bridge import BridgeRun
from sqlalchemy import text

from app.core.config import Settings
from app.core.ops_bridge import TRANSPORT_OPERATIONS, FailureRecorder, TelegramAlertSender, _sqlstate
from app.core.ops_console import telemetry_engine

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.asyncio
LOCATION = "kor-travel-transport"
_APP_FRAME = '  File "/workspace/app/loaders/x.py", line 9, in load'


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    dsn = os.getenv("TEST_DATABASE_URL", "")
    if not dsn.startswith("postgres") or os.getenv("KOR_TRAVEL_TRANSPORT_TEST_DATABASE") != "1":
        pytest.skip("PostgreSQL 통합 시험(TEST_DATABASE_URL)")
    eng = telemetry_engine(dsn)
    try:
        yield eng
    finally:
        await eng.dispose()


class FakeGraphQL:
    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}

    async def execute(self, operation: str, variables: dict[str, Any]) -> dict[str, Any]:
        run = self.runs[variables["runId"]]
        run.setdefault("repositoryOrigin", {"repositoryLocationName": LOCATION})
        if operation == "KtOpsTransportRunTail":
            assert 0 < variables["limit"] <= 1000
            return {"logsForRun": {"__typename": "EventConnection",
                                   "events": run["eventConnection"]["events"]}}
        assert operation == "KtOpsTransportRunFinished"
        return {"runOrError": {k: v for k, v in run.items() if k != "eventConnection"}}


def _failed_run(run_id: str, job: str, *, error_class: str = "ValueError") -> dict[str, Any]:
    now = time.time()
    return {
        "__typename": "Run", "runId": run_id, "jobName": job, "status": "FAILURE",
        "startTime": now - 30, "endTime": now, "parentRunId": None,
        "tags": [{"key": "dagster/schedule_name", "value": "nightly"},
                 {"key": "dagster/failure_reason", "value": "STEP_FAILURE"}],
        "eventConnection": {"events": [{
            "__typename": "ExecutionStepFailureEvent", "stepKey": "load_step[3]",
            "timestamp": str(int(now * 1000)), "message": "step failed",
            "error": {
                "className": "DagsterExecutionStepExecutionError",
                "message": "wrapper", "stack": [],
                "cause": {"className": error_class,
                          "message": f"bad row id=42 run={run_id} serviceKey=abc",
                          "stack": [_APP_FRAME],
                          "cause": None},
            },
        }]},
    }


def _ok_run(run_id: str, job: str) -> dict[str, Any]:
    now = time.time()
    return {"__typename": "Run", "runId": run_id, "jobName": job, "status": "SUCCESS",
            "startTime": now - 5, "endTime": now + 1, "parentRunId": None, "tags": [],
            "eventConnection": {"events": []}}


async def _finish(engine: AsyncEngine, recorder: FailureRecorder, fake: FakeGraphQL,
                  run: dict[str, Any]) -> None:
    bridge_run = BridgeRun(run["runId"], LOCATION, run["jobName"], run["status"],
                           run["endTime"], run["startTime"], run["endTime"])
    fake.runs[run["runId"]] = run
    async with engine.begin() as conn:
        await recorder(conn, bridge_run)


async def test_failure_signature_lifecycle_and_alert_delivery(engine: AsyncEngine) -> None:
    job = f"t329_job_{uuid.uuid4().hex[:8]}"
    fake = FakeGraphQL()
    recorder = FailureRecorder(fake, telegram_enabled=True)  # type: ignore[arg-type]
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    await _finish(engine, recorder, fake, _failed_run(first, job))
    await _finish(engine, recorder, fake, _failed_run(first, job))  # 재처리 — 두 번 세지 않는다
    await _finish(engine, recorder, fake, _failed_run(second, job))  # 1시간 안 재발 — 경보 묶음
    async with engine.connect() as conn:
        sig = (await conn.execute(text(
            "SELECT signature, count_total, state, components, sample_message "
            "FROM ops_console.ops_failure_signature WHERE $1 = ANY(job_keys)".replace(
                "$1", "CAST(:job AS text)")), {"job": f"{LOCATION}:{job}"})).one()
        deliveries = (await conn.execute(text(
            "SELECT run_id, status FROM ops_console.ops_alert_delivery WHERE signature = :s"),
            {"s": sig[0]})).all()
        summary = (await conn.execute(text(
            "SELECT trigger_kind, trigger_name, signature, duration_ms FROM ops_console.ops_run_summary "
            "WHERE run_id = :r"), {"r": first})).one()
        events = (await conn.execute(text(
            "SELECT kind, data FROM ops_console.ops_event WHERE topic = 'failure.signature' AND key = :s "
            "ORDER BY seq"), {"s": sig[0]})).all()
    components = sig[3] if isinstance(sig[3], dict) else json.loads(sig[3])
    assert sig[0].startswith("v1:") and sig[1] == 2 and sig[2] == "open"
    assert components["root_error_class"] == "ValueError"  # Dagster wrapper를 벗긴다
    assert components["step_key_normalized"] == "load_step"
    assert components["app_frame"] == "app.loaders.x:load"
    assert "abc" not in (sig[4] or "")  # 표본 message도 가린다
    assert deliveries == [(first, "pending")]
    assert summary[0] == "schedule" and summary[1] == "nightly" and summary[2] == sig[0]
    assert [k for k, _ in events] == ["signature.created", "signature.recurred"]
    assert all("message" not in d and "sample_message" not in d for _, d in events)

    ok = str(uuid.uuid4())
    await _finish(engine, recorder, fake, _ok_run(ok, job))
    third = str(uuid.uuid4())
    await _finish(engine, recorder, fake, _failed_run(third, job))  # 해소 뒤 재발 → 다시 경보
    async with engine.connect() as conn:
        state = await conn.scalar(text(
            "SELECT state FROM ops_console.ops_failure_signature WHERE signature = :s"), {"s": sig[0]})
        runs = set((await conn.execute(text(
            "SELECT run_id FROM ops_console.ops_alert_delivery WHERE signature = :s"),
            {"s": sig[0]})).scalars())
    assert state == "open" and runs == {first, third}

    sent: list[dict[str, Any]] = []

    def telegram(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    settings = Settings(kt_ops_telegram_bot_token="123:abc", kt_ops_telegram_chat_id="-1")
    sender = TelegramAlertSender(settings, transport=httpx.MockTransport(telegram))
    async with engine.begin() as conn:  # TTL을 지난 것처럼
        await conn.execute(text("UPDATE ops_console.ops_alert_delivery SET next_attempt_at = now() "
                                "WHERE signature = :s"), {"s": sig[0]})
    await sender.sweep(engine, limit=100)
    mine = [m["text"] for m in sent if sig[0] in m["text"]]  # 다른 시험의 남은 행도 함께 간다
    assert len(mine) == 2 and all(t.startswith(f"[transport] {job} · {sig[0]}") for t in mine)
    async with engine.connect() as conn:
        statuses = set((await conn.execute(text(
            "SELECT status FROM ops_console.ops_alert_delivery WHERE signature = :s"),
            {"s": sig[0]})).scalars())
    assert statuses == {"sent"}


async def test_infra_failures_get_a_fixed_signature_without_telegram(engine: AsyncEngine) -> None:
    job = f"t329_job_{uuid.uuid4().hex[:8]}"
    fake = FakeGraphQL()
    recorder = FailureRecorder(fake, telegram_enabled=True)  # type: ignore[arg-type]
    run = _failed_run(str(uuid.uuid4()), job)
    run["tags"] = [{"key": "dagster/failure_reason", "value": "UNEXPECTED_TERMINATION"}]
    run["eventConnection"] = {"events": []}
    await _finish(engine, recorder, fake, run)
    async with engine.connect() as conn:
        delivered = await conn.scalar(text(
            "SELECT status FROM ops_console.ops_alert_delivery WHERE signature = "
            "'infra:UNEXPECTED_TERMINATION' AND run_id = :r"), {"r": run["runId"]})
        signature = await conn.scalar(text(
            "SELECT signature FROM ops_console.ops_run_summary WHERE run_id = :r"), {"r": run["runId"]})
    # 경보 등급을 낮춘다 — 보내지 않고 suppressed로만 남긴다(§8).
    assert signature == "infra:UNEXPECTED_TERMINATION" and delivered in (None, "suppressed")


async def test_failed_delivery_waits_for_backoff(engine: AsyncEngine) -> None:
    job = f"t329_job_{uuid.uuid4().hex[:8]}"
    fake = FakeGraphQL()
    recorder = FailureRecorder(fake, telegram_enabled=True)  # type: ignore[arg-type]
    run = _failed_run(str(uuid.uuid4()), job, error_class=f"E{uuid.uuid4().hex[:6]}")
    await _finish(engine, recorder, fake, run)
    calls: list[int] = []

    def limited(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429)

    settings = Settings(kt_ops_telegram_bot_token="123:abc", kt_ops_telegram_chat_id="-1")
    sender = TelegramAlertSender(settings, transport=httpx.MockTransport(limited))
    for _ in range(4):  # 연달아 sweep해도 backoff가 지나기 전에는 다시 보내지 않는다
        await sender.sweep(engine, limit=100)
    async with engine.connect() as conn:
        row = (await conn.execute(text(
            "SELECT status, attempts FROM ops_console.ops_alert_delivery WHERE run_id = :r"),
            {"r": run["runId"]})).one()
    assert row == ("failed", 1)


async def test_private_messages_are_not_stored_and_bad_runs_are_skipped(
    engine: AsyncEngine,
) -> None:
    job = f"t329_job_{uuid.uuid4().hex[:8]}"
    fake = FakeGraphQL()
    recorder = FailureRecorder(fake, telegram_enabled=False)  # type: ignore[arg-type]
    run = _failed_run(str(uuid.uuid4()), job, error_class=f"E{uuid.uuid4().hex[:6]}")
    cause = run["eventConnection"]["events"][0]["error"]["cause"]
    cause["message"] = '잘못된 값: "서울특별시 종로구 세종대로 209"'
    await _finish(engine, recorder, fake, run)
    async with engine.connect() as conn:
        sample = await conn.scalar(text(
            "SELECT s.sample_message FROM ops_console.ops_failure_signature s JOIN "
            "ops_console.ops_failure_occurrence o USING (signature) WHERE o.run_id = :r"),
            {"r": run["runId"]})
    assert sample is not None and "세종대로" not in sample

    broken = _failed_run(str(uuid.uuid4()), job)
    broken["startTime"] = "not-a-number"  # 이 run만 기록 실패 — 예외가 주기를 멈추지 않는다
    await _finish(engine, recorder, fake, broken)


async def test_dagster_outage_retries_the_cycle_then_records_without_facts(
    engine: AsyncEngine,
) -> None:
    from kortravelcommon.ops.dagster_bridge import DagsterUnavailable

    class Down:
        async def execute(self, operation: str, variables: dict[str, Any]) -> dict[str, Any]:
            raise DagsterUnavailable("HTTP_502")

    recorder = FailureRecorder(Down(), telegram_enabled=False)  # type: ignore[arg-type]
    run_id = str(uuid.uuid4())
    run = BridgeRun(run_id, LOCATION, f"t329_job_{uuid.uuid4().hex[:8]}", "SUCCESS",
                    time.time(), time.time() - 1, time.time())
    for _ in range(2):  # 주기 전체를 되돌려 다음 주기가 다시 처리한다
        with pytest.raises(DagsterUnavailable):
            async with engine.begin() as conn:
                await recorder(conn, run)
    async with engine.begin() as conn:  # 세 번째에는 사실 없이라도 기록하고 넘어간다
        await recorder(conn, run)
    async with engine.connect() as conn:
        status = await conn.scalar(text(
            "SELECT status FROM ops_console.ops_run_summary WHERE run_id = :r"), {"r": run_id})
    assert status == "SUCCESS"


async def test_different_repository_origin_is_ignored(engine: AsyncEngine) -> None:
    fake = FakeGraphQL()
    recorder = FailureRecorder(fake, telegram_enabled=True)  # type: ignore[arg-type]
    run = _failed_run(str(uuid.uuid4()), "other_location")
    run["repositoryOrigin"] = {"repositoryLocationName": "outside"}
    await _finish(engine, recorder, fake, run)
    async with engine.connect() as conn:
        assert await conn.scalar(text(
            "SELECT run_id FROM ops_console.ops_run_summary WHERE run_id = :r"), {"r": run["runId"]}) is None


async def test_graphql_documents_match_dagster_schema() -> None:
    from dagster_graphql.schema import create_schema
    from graphql import parse, validate

    schema = create_schema().graphql_schema
    for operation, document in TRANSPORT_OPERATIONS.items():
        assert not validate(schema, parse(document)), operation
    assert _sqlstate({"className": "wrapper", "cause": {"className": "asyncpg.exceptions.QueryCanceledError"}}) == "57014"


async def test_tail_uses_dagster_page_bound_and_matching_cursor() -> None:
    import base64
    from unittest.mock import AsyncMock

    run = BridgeRun("tail", LOCATION, "job", "SUCCESS", 3.0, 1.0, 2.0)
    conn = AsyncMock()
    conn.scalar.return_value = base64.b64encode(b'{"type":"STORAGE_ID","value":3100}').decode()
    graphql = AsyncMock()
    graphql.execute.side_effect = [
        {"runOrError": {"__typename": "Run", "runId": run.run_id,
                        "repositoryOrigin": {"repositoryLocationName": LOCATION}}},
        {"logsForRun": {"__typename": "EventConnection", "events": [{"__typename": "RunSuccessEvent"}]}},
    ]
    result = await FailureRecorder(graphql, telegram_enabled=False)._fetch(conn, run)
    operation, variables = graphql.execute.await_args.args
    assert operation == "KtOpsTransportRunTail"
    assert 0 < variables["limit"] <= 1000
    cursor = json.loads(base64.b64decode(variables["afterCursor"]))
    assert cursor["value"] + variables["limit"] == 3100
    assert result["runOrError"]["eventConnection"]["events"] == [{"__typename": "RunSuccessEvent"}]


@pytest.mark.parametrize("success_cycle", [None, 1, 3])
async def test_two_canceled_runs_retry_until_batch_commit(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, success_cycle: int | None,
) -> None:
    from kortravelcommon.ops.dagster_bridge import DagsterUnavailable

    from app.core.ops_bridge import OpsBridge

    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    runs = {}
    for run_id in (first, second):
        run = _failed_run(run_id, f"job_{run_id[:8]}")
        run.update(status="CANCELED", updateTime=run["endTime"],
                   repositoryOrigin={"repositoryLocationName": LOCATION})
        run["tags"].append({"key": "dagster/max_runtime", "value": "10"})
        runs[run_id] = {k: v for k, v in run.items() if k != "eventConnection"}

    async def execute(operation: str, variables: dict[str, Any]) -> dict[str, Any]:
        if operation == "KtOpsRunsUpdatedSince":
            return {"runsOrError": {"__typename": "Runs", "results": list(runs.values())}}
        if operation == "KtOpsRunEvents":
            return {"logsForRun": {"__typename": "EventConnection", "events": []}}
        run_id = variables["runId"]
        if operation == "KtOpsTransportRunFinished":
            if run_id == first and cycle > (success_cycle or 1):
                raise DagsterUnavailable("HTTP_502")
            return {"runOrError": dict(runs[run_id])}
        assert operation == "KtOpsTransportRunTail"
        if run_id == first and cycle == success_cycle:
            return {"logsForRun": {"__typename": "EventConnection", "events": [
                {"__typename": "RunFailureEvent", "message": "private event"},
            ]}}
        raise DagsterUnavailable("HTTP_500")

    ops = OpsBridge(Settings(), engine=engine)
    monkeypatch.setattr(ops.graphql, "execute", execute)
    try:
        for cycle in range(1, 6):
            if cycle < 5:
                with pytest.raises(DagsterUnavailable):
                    await ops._poll_once()
            else:
                assert await ops._poll_once() is not None
            async with engine.connect() as conn:
                rows = (await conn.execute(text(
                    "SELECT run_id, signature, trigger_name FROM ops_console.ops_run_summary "
                    "WHERE run_id IN (:a, :b)"), {"a": first, "b": second})).all()
            if cycle < 5:
                assert not rows
                assert "eventConnection" not in ops.recorder._retry_metadata[first]
        assert not ops.recorder._retry_metadata
        assert not ops.recorder._unavailable
        assert {row.run_id for row in rows} == {first, second}
        for row in rows:
            assert row.signature.startswith("CANCELED:max_runtime:")
            assert row.trigger_name == "nightly"
    finally:
        await ops.stop()
