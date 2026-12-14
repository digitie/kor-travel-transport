"""Transport 동작의 현재 권한을 REST와 화면 안내에서 함께 검증한다."""

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, call
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from kortravelcommon.ops.action_store import ActionBegin, ActionRecord
from kortravelcommon.ops.live import Principal
from kortravelcommon.ops.models import OpsActionRequest

from app.core import ops_actions, ops_live, ops_rest
from app.core.config import Settings

TOKEN = "t" * 40
ACTOR = "operator"
BODY = {"action": "failure.ack", "target": {"kind": "signature", "id": "sig"}}


@pytest.fixture
async def api():
    settings = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:",
                        transport_admin_write_token=TOKEN, transport_ops_action_grants=None)
    runtime = ops_live.OpsRuntime(settings, fallback_engine=Mock())
    rest = ops_rest.OpsRest(runtime)
    rest.enabled = True
    rest.actions = AsyncMock()
    rest.reads = AsyncMock()
    rest.reads.snapshot.return_value = {}
    rest.reads.rows.return_value = []
    rest.dagster.catalog = AsyncMock(return_value={
        "jobs": [{"name": "fuel_collection_job", "hasLaunchExecutionPermission": True},
                 {"name": "other", "hasLaunchExecutionPermission": True}],
        "schedules": [{"name": "daily", "scheduleState": {"status": "STOPPED", "hasStartPermission": True}}],
        "sensors": [{"name": "watch", "sensorState": {"status": "RUNNING"}}],
    })
    app = FastAPI()
    app.include_router(ops_live.build_ops_router(runtime, not_found_detail="missing",
                                                actions=tuple(ops_actions.TIERS)))
    app.include_router(ops_rest.build_router(rest, runtime, not_found_detail="missing"))
    headers = {ops_live.ADMIN_TOKEN_HEADER: TOKEN, ops_live.ACTOR_HEADER: ACTOR}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=headers) as client:
        yield client, settings, ops_live.subject_for(settings, ACTOR), rest


def ledger(actor: str) -> ActionRecord:
    now = datetime.now(UTC)
    return ActionRecord(actor=actor, action_id=str(uuid4()), action="failure.ack", target_kind="signature",
                        target_id="sig", tier=0, reason=None, request_fingerprint="fp", request_id=None,
                        state="completed", result="accepted", http_status=200, effect=None, reason_code=None,
                        lease_until=None, created_at=now, updated_at=now, attempt=1, params={},
                        dry_run=False, recovered_request_id=None)


async def test_server_grants_filter_capabilities_catalog_and_switches(api, monkeypatch):
    client, settings, sub, rest = api
    assert (await client.get("/capabilities")).json()["data"]["actions"] == list(ops_actions.TIERS)
    assert not ops_live.action_access(settings, Principal(sub, ops_live.ADMIN_SCOPES)).actions
    monkeypatch.setattr(ops_live, "ADMIN_SCOPES", frozenset({"ops:read"}))
    assert (await client.get("/capabilities")).json()["data"]["actions"] == []
    settings.transport_ops_action_grants = {sub: frozenset({"schedule.start", "job.launch", "location.reload"})}
    caps = (await client.get("/capabilities")).json()["data"]
    assert caps["actions"] == ["job.launch", "schedule.start"]
    jobs = (await client.get("/dagster/catalog")).json()["data"]["locations"][0]["jobs"]
    assert [row["allowed_actions"][0].get("disabled_reason") for row in jobs] == [None, "JOB_LAUNCH_UNAVAILABLE"]
    switches = (await client.get("/dagster/schedules")).json()["data"]["items"]
    assert [[a["action"] for a in row["allowed_actions"]] for row in switches] == [["schedule.start"], []]
    settings.transport_ops_action_grants = {}
    assert (await client.get("/capabilities", headers={"x-transport-admin-actions": "job.launch"})).json()["data"]["actions"] == []
    jobs = (await client.get("/dagster/catalog")).json()["data"]["locations"][0]["jobs"]
    assert all(not row["allowed_actions"] for row in jobs)


@pytest.mark.parametrize("remaining", [frozenset(), frozenset({"failure.mute"})])
async def test_revocation_blocks_replay_lookup_and_recovery_before_lease_expiry(api, remaining):
    client, settings, sub, rest = api
    record = ledger(sub)
    url = "/actions/" + record.action_id
    headers = {"Idempotency-Key": record.action_id}
    rest.actions.begin.return_value = ActionBegin("replay", record)
    rest.actions.store.get.return_value = record
    assert (await client.post("/actions", headers=headers, json=BODY)).status_code == 200
    assert (await client.get(url)).status_code == 200
    settings.transport_ops_action_grants = {sub: remaining}
    rest.actions.reset_mock()
    rest.actions.store.get.return_value = replace(record, result="unknown")
    assert (await client.post("/actions", headers=headers, json=BODY)).status_code == 403
    assert (await client.get(url)).status_code == 404
    assert (await client.post(url + "/recover", json={})).status_code == 404
    expected = call.store.get(sub, record.action_id, allowed_actions=remaining)
    assert rest.actions.mock_calls == ([expected, expected] if remaining else [])
    rest.reads.rows.assert_not_awaited()


async def test_foreign_record_and_revocation_during_observation(api):
    client, settings, sub, rest = api
    record = replace(ledger(sub), result="unknown")
    url = "/actions/" + record.action_id
    rest.actions.store.get.return_value = replace(record, actor="other")
    assert (await client.get(url)).status_code == 404
    rest.actions.observed.assert_not_awaited()
    rest.actions.store.get.return_value = record

    async def revoke(_record):
        settings.transport_ops_action_grants = {}
        return ops_actions.Decision("unchanged")

    rest.actions.observed.side_effect = revoke
    assert (await client.get(url)).status_code == 404
    settings.transport_ops_action_grants = None
    assert (await client.post(url + "/recover", json={})).status_code == 404
    rest.actions.store.resolve_unknown.assert_not_awaited()
    rest.actions.store.reopen_for_recover.assert_not_awaited()
    rest.actions.finalize.assert_not_awaited()


async def test_failure_unknown_never_resends_and_explicit_null_memo_is_preserved(api):
    client, settings, sub, rest = api
    record = replace(ledger(sub), result="unknown", params={"memo": None})
    settings.transport_ops_action_grants = {sub: frozenset({"failure.ack"})}
    rest.actions.store.get.return_value = record
    rest.actions.observed.return_value = None
    response = await client.post("/actions/" + record.action_id + "/recover", json={})
    assert response.status_code == 409
    assert response.json()["code"] == "RECOVERY_NEEDS_OPERATOR"
    rest.actions.store.reopen_for_recover.assert_not_awaited()
    body = OpsActionRequest(**BODY, params=record.params)
    assert ops_actions.validate(body, record.action_id) == body


def test_common_validation_and_transport_disablement():
    actor = ops_live.AdminPrincipal("sub", frozenset({"ops:read"}))
    grants = {"failure.mute", "failure.unmute", "run.force_terminate"}
    settings = Settings(_env_file=None, transport_ops_action_grants={"sub": grants})
    access = ops_live.action_access(settings, actor)
    actions = ops_actions.failure_actions(access, "resolved")
    assert [(a.action, a.disabled_reason) for a in actions] == [
        ("failure.mute", "SIGNATURE_RESOLVED"), ("failure.unmute", None),
    ]
    assert all(not a.disabled_reason for a in ops_actions.failure_actions(access, "acked"))
    run = str(uuid4())
    [force] = ops_actions.run_actions(access, {"status": "STARTED"}, run)
    assert (force.disabled_reason, force.confirm_phrase) == ("RUN_NOT_CANCELING", run[:8])
    for name, target, params in [("failure.mute", BODY["target"], {"hours": True}),
                                 ("schedule.start", {"kind": "schedule", "id": "daily"}, {"bad": 1})]:
        with pytest.raises(ops_actions.OpsError, match="BAD_PARAMS"):
            ops_actions.validate(OpsActionRequest(action=name, target=target, params=params,
                                                  reason="운영 점검을 위해 실행"), str(uuid4()))


async def test_permitted_launch_requires_fresh_confirmation_before_reopening(api):
    client, settings, sub, rest = api
    record = replace(ledger(sub), action="job.launch", target_kind="job", target_id="fuel_collection_job",
                     result="unknown", tier=2, request_id=str(uuid4()))
    settings.transport_ops_action_grants = {sub: frozenset({"job.launch"})}
    rest.actions.store.get.return_value = record
    rest.actions.observed.return_value = None
    rest.actions.store.reopen_for_recover.return_value = "new-token"
    rest.actions.finalize.return_value = replace(record, result="accepted", http_status=202)
    url = "/actions/" + record.action_id + "/recover"
    assert (await client.post(url, json={})).status_code == 422
    rest.actions.observed.assert_not_awaited()
    rest.actions.store.reopen_for_recover.assert_not_awaited()
    reason = "수집 범위를 확인했습니다"
    assert (await client.post(url, json={"reason": reason})).status_code == 202
    kwargs = rest.actions.finalize.await_args.kwargs
    assert kwargs["req"].reason == reason
    assert (kwargs["actor"], kwargs["token"], kwargs["request_id"]) == (sub, "new-token", record.request_id)


async def test_mismatch_hides_revoked_record_and_tier_drift_blocks_observation(api):
    client, settings, sub, rest = api
    record = replace(ledger(sub), result="unknown", tier=3)
    rest.actions.store.get.return_value = record
    assert (await client.get("/actions/" + record.action_id)).status_code == 409
    rest.actions.observed.assert_not_awaited()
    settings.transport_ops_action_grants = {sub: frozenset({"schedule.start"})}
    rest.actions.begin.return_value = ActionBegin("mismatch", record)
    response = await client.post("/actions", headers={"Idempotency-Key": record.action_id},
                                 json={"action": "schedule.start", "target": {"kind": "schedule", "id": "daily"}})
    assert response.status_code == 404
    rest.actions.finalize.assert_not_awaited()


async def test_overview_limits_recent_history_to_current_actor_and_action_grants(api):
    client, settings, sub, rest = api
    settings.transport_ops_action_grants = {sub: frozenset({"failure.ack"})}
    rest.datasets = AsyncMock(return_value=ops_rest.OpsDatasets(items=[]))
    rest.dagster.runs = AsyncMock(return_value=([], 0))

    async def rows(sql, params=None):
        if "ops_action" in sql:
            assert "actor = :actor" in sql and "action = ANY" in sql
            assert params == {"actor": sub, "names": ["failure.ack"]}
            return [{"action_id": str(uuid4()), "action": "failure.ack", "target_kind": "signature",
                     "target_id": "sig", "result": "accepted", "actor": sub, "at": datetime.now(UTC)}]
        return [{"n": 0}]

    rest.reads.rows.side_effect = rows
    data = (await client.get("/overview")).json()["data"]
    assert [row["action"] for row in data["recent_actions"]] == ["failure.ack"]
    settings.transport_ops_action_grants = {}
    data = (await client.get("/overview")).json()["data"]
    assert "recent_actions" not in data["provided"] and not data["recent_actions"]
