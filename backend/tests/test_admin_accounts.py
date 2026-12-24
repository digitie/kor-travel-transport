"""관리자 계정이 여럿일 때 나누는 것: 동작 기록의 이름, 기록을 볼 수 있는 범위, 실시간 채널."""

from __future__ import annotations

import asyncio
import json
from base64 import urlsafe_b64encode
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from kortravelcommon.ops.ticket import issue_ticket
from sqlalchemy import text

from app.core import ops_console, ops_live
from app.main import create_app
from test_ops_rest import PG_URL, TOKEN, needs_pg, settings

ORIGIN = "https://admin.test"
KEY = "live-ticket-key-" * 3


def account(name: str, roles: str) -> dict[str, str]:
    """관리 화면 서버가 로그인한 계정마다 싣는 헤더."""
    return {"X-Transport-Admin-Token": TOKEN, "X-Transport-Admin-Actor": name.encode().hex(),
            "X-Transport-Admin-Actor-Name": name, "X-Transport-Admin-Roles": roles}


def database(statement: str, params=None) -> list:
    async def run() -> list:
        engine = ops_console.telemetry_engine(PG_URL)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(statement), params)
                return list(result.all()) if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(run())


def signature() -> str:
    value = f"sig-{uuid4()}"
    database("INSERT INTO ops_console.ops_failure_signature (signature, components, job_keys, first_seen_at, "
             "last_seen_at, count_total, last_run_id, state) "
             "VALUES (:s, '{}', '{}', now(), now(), 1, 'run', 'open')", {"s": value})
    return value


def acknowledge(client: TestClient, headers: dict[str, str], target: str, action_id: str):
    return client.post("/v1/ops/actions", headers={**headers, "Idempotency-Key": action_id}, json={
        "action": "failure.ack", "target": {"kind": "signature", "id": target}})


@needs_pg
def test_actions_keep_the_name_of_each_account() -> None:
    first, second = f"first-{uuid4().hex[:8]}", f"second-{uuid4().hex[:8]}"
    signatures = {first: signature(), second: signature()}
    owner, operator = account(first, "admin"), account(second, "operator")
    with TestClient(create_app(settings(PG_URL))) as client:
        ids = {}
        for name, headers in ((first, owner), (second, operator)):
            ids[name] = str(uuid4())
            done = acknowledge(client, headers, signatures[name], ids[name])
            assert done.json()["data"]["effect"]["actor_name"] == name, done.text
            seen = client.get(f"/v1/ops/failures/{signatures[name]}", headers=headers).json()["data"]["signature"]
            assert seen["ack"]["by"] == name

        def audit(headers: dict[str, str], query: str) -> str:
            rows = client.get("/v1/ops/logs/console", params={"source": "audit", "q": query}, headers=headers)
            listed = client.get("/v1/ops/logs", params={"source": "audit", "q": query}, headers=headers)
            assert rows.status_code == listed.status_code == 200
            assert len(rows.json()["data"]["items"]) == len(listed.json()["data"]["items"])
            return rows.text + listed.text

        # 관리자는 두 계정의 기록을, 운영자는 자기 기록만 본다.
        assert first in audit(owner, signatures[first]) and second in audit(owner, signatures[second])
        assert second in audit(operator, signatures[second])
        assert first not in audit(operator, signatures[first])
        # 관리자는 남의 동작을 읽기만 하고 이어받지 못한다. 운영자는 남의 번호를 열 수 없다.
        seen = client.get(f"/v1/ops/actions/{ids[second]}", headers=owner)
        assert seen.status_code == 200, seen.text
        assert (seen.json()["data"]["actor_name"], seen.json()["data"]["read_only"]) == (second, True)
        assert client.post(f"/v1/ops/actions/{ids[second]}/recover", headers=owner, json={}).status_code == 404
        assert client.get(f"/v1/ops/actions/{ids[first]}", headers=operator).status_code == 404


@needs_pg
def test_overview_tells_abandoned_actions_from_running_ones() -> None:
    """처리하던 프로세스가 끝을 남기지 못한 동작은 "결과 미확정", 아직 처리하는 동작은 "처리 중"(null)이다."""
    owner = account(f"owner-{uuid4().hex[:8]}", "admin")
    abandoned, running = str(uuid4()), str(uuid4())
    with TestClient(create_app(settings(PG_URL))) as client:
        for action_id, lease in ((abandoned, "now() - interval '1 minute'"), (running, "now() + interval '1 minute'")):
            database("INSERT INTO ops_console.ops_action (actor, action_id, action, target_kind, target_id, tier, "
                     "request_fingerprint, state, lease_until, attempt_token) VALUES (:actor, CAST(:id AS uuid), 'failure.ack', "
                     f"'signature', 'sig', 1, 'test', 'in_progress', {lease}, gen_random_uuid())",
                     {"actor": owner["X-Transport-Admin-Actor"], "id": action_id})
        recent = client.get("/v1/ops/overview", headers=owner).json()["data"]["recent_actions"]
        found = {row["action_id"]: row["result"] for row in recent}
    assert (found[abandoned], found[running]) == ("unknown", None)


@needs_pg
def test_refused_actions_keep_the_account_name() -> None:
    """거절된 동작은 동작 기록에 남지 않는다. 요청 로그에 계정 이름, 상태, 사유 코드가 남는다."""
    name = f"운영자-{uuid4().hex[:8]}"
    quoted = "".join(f"%{byte:02X}" for byte in name.encode())
    run = {"kind": "run", "id": str(uuid4())}
    requests = [
        ("operator", {"action": "run.force_terminate", "target": run}, 403, "FORBIDDEN"),
        ("operator", {"action": "job.launch", "target": {"kind": "job", "id": "fuel_collection_job"},
                      "reason": "수집 범위를 확인했습니다", "params": {"force": True}}, 422, "BAD_PARAMS"),
        ("operator", {"action": "failure.ack", "target": {"kind": "signature", "id": f"sig-{uuid4()}"}},
         404, "SIGNATURE_NOT_FOUND"),
        ("viewer", {"action": "run.cancel", "target": run}, 403, None),
    ]
    with TestClient(create_app(settings(PG_URL))) as client:
        for role, body, status, _ in requests:
            headers = {**account(name, role), "X-Transport-Admin-Actor": "0" * 64,
                       "X-Transport-Admin-Actor-Name": quoted, "Idempotency-Key": str(uuid4())}
            assert client.post("/v1/ops/actions", headers=headers, json=body).status_code == status
    rows = database("SELECT status, error_code FROM ops_console.ops_request_log WHERE actor = :a ORDER BY at", {"a": name})
    assert [tuple(row) for row in rows] == [(status, code) for _, _, status, code in requests]


@needs_pg
@pytest.mark.parametrize("role", ["operator", "admin"])
def test_actions_are_not_sent_over_the_live_channel(role: str) -> None:
    config = settings(PG_URL).model_copy(update={"kt_ops_live_ticket_secret": KEY, "kt_ops_live_allowed_origins": ORIGIN})
    owner, reader = account(f"owner-{uuid4().hex[:8]}", "admin"), account(f"reader-{uuid4().hex[:8]}", role)
    target, action_id = signature(), str(uuid4())
    with TestClient(create_app(config)) as client:
        caps = client.get("/v1/ops/capabilities", headers=reader).json()
        assert "action" not in caps["data"]["topics"]
        spec = {"sub_id": "a", "topic": "action", "since": caps["meta"]["live_cursor"]}
        encoded = urlsafe_b64encode(json.dumps([spec]).encode()).decode().rstrip("=")
        session = client.get("/v1/ops/live/session", headers=reader).json()
        ticket = issue_ticket(KEY, aud=session["aud"], sub=session["sub"], scopes=session["scopes"], origin=ORIGIN)
        with client.websocket_connect("/v1/ops/live", headers={"Origin": ORIGIN},
                                      subprotocols=["kt-ops-live.v1", ticket]) as ws:
            hello = ws.receive_json()
            assert "action" not in hello["topics_allowed"]
            ws.send_json({"type": "subscribe", "id": "a", "subs": [spec]})
            refused = ws.receive_json()
            assert acknowledge(client, owner, target, action_id).status_code == 200
        polled = client.get("/v1/ops/live/events", params={"subs": encoded}, headers=reader)
    assert refused["type"] == "error", refused
    assert polled.status_code == 422, polled.text
    [(stored,)] = database("SELECT count(*) FROM ops_console.ops_event WHERE topic = 'action' AND key LIKE '%' || :id || '%'",
                           {"id": action_id})
    assert stored == 1
