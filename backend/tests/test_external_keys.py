# SPDX-License-Identifier: GPL-3.0-or-later
"""실제 PostgreSQL과 합성 자격 정보로 조회 경계 및 수명주기를 확인한다."""

import hashlib
import hmac
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text

from app.core.external_reads import POLICY, READ_PROOF
from app.main import create_app

ADMIN = "a7" * 24
FUEL = "f1" * 24
EV = "e2" * 24
OWNER = {"x-transport-admin-token": ADMIN, "x-transport-admin-roles": "admin", "x-transport-admin-actor": "tester"}
KEYS = "/v1/admin/api-keys"
PATH = "/v1/transport/providers"
BODY = {"label": "회귀 검사", "per_minute": 2, "per_day": 4}
SITE = "https://map.example.org"


@pytest.fixture
def guarded(test_settings):
    test_settings.transport_admin_write_token = ADMIN
    test_settings.transport_admin_roles_required = True
    test_settings.transport_fuel_map_token = FUEL
    test_settings.transport_ev_map_token = EV
    test_settings.transport_parking_web_token = PARKING
    test_settings.transport_parking_web_token_next = PARKING_NEXT
    with TestClient(create_app(test_settings)) as client:
        fixed = time.time()
        client.app.state.external_reads.keys._clock = lambda: fixed
        yield client


def issue(client, **changes):
    reply = client.post(KEYS, headers=OWNER, json=BODY | changes)
    assert reply.status_code == 201, reply.status_code
    assert "no-store" in reply.headers["cache-control"]
    return reply.json()["api_key"], reply.json()["item"]["id"]


def test_health_is_public_and_exposes_only_release_metadata(guarded):
    response = guarded.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"status", "release_sha", "reference_payload_fingerprint", "reference_artifacts"}
    assert body["status"] == "ok"
    assert body["release_sha"] == guarded.app.state.settings.release_sha
    fingerprint = body["reference_payload_fingerprint"]
    assert fingerprint is None or (len(fingerprint) == 64 and all(c in "0123456789abcdef" for c in fingerprint))
    assert body["reference_artifacts"] == ("enabled" if fingerprint else "disabled")


def test_separate_service_and_app_credentials(guarded):
    client = guarded
    assert client.get(PATH).status_code == 401
    assert client.get(PATH, headers={"x-transport-listener": "public", "x-forwarded-for": "127.0.0.1"}).status_code == 401
    proof = hmac.new(ADMIN.encode(), b"transport-admin-read-v1", hashlib.sha256).hexdigest()
    assert client.get(PATH, headers={READ_PROOF: proof}).status_code == 200
    assert client.get(PATH, headers={READ_PROOF: FUEL}).status_code == 401
    assert client.get("/v1/transport/ev/map", headers={READ_PROOF: FUEL}).status_code == 401
    assert client.get("/v1/transport/fuel/statistics", headers={READ_PROOF: EV}).status_code == 401
    assert client.get("/v1/transport/features/places", headers={READ_PROOF: FUEL}).status_code == 401
    assert client.get("/v1/transport/features/places?kind=fuel_station", headers={READ_PROOF: FUEL}).status_code == 200
    assert client.get("/v1/transport/ev/map", headers={READ_PROOF: EV}).status_code == 422
    assert client.post("/v1/transport/fuel/nearby", headers={READ_PROOF: FUEL}, json={}).status_code == 422
    assert client.get(KEYS, headers={READ_PROOF: proof}).status_code == 403


def test_key_roles_limits_refresh_and_revocation(guarded):
    client = guarded
    for roles in ("viewer", "operator", ""):
        headers = OWNER | {"x-transport-admin-roles": roles}
        assert client.get(KEYS, headers=headers).status_code == 403
        assert client.post(KEYS, headers=headers, json=BODY).status_code == 403
    assert client.post(KEYS, headers=OWNER, json=BODY | {"scopes": ["public:other"]}).status_code == 422
    token, key_id = issue(client)
    header = {POLICY.header: token}
    assert client.get(PATH, params={"key": token}, headers={"origin": SITE}).status_code == 403
    assert client.get(PATH, headers=header).status_code == 200
    reply = client.head(PATH, headers=header)
    assert reply.status_code == 200 and not reply.content
    blocked = client.get(PATH, headers=header)
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    target = f"{KEYS}/{key_id}"
    assert client.patch(target, json={"per_minute": None}, headers=OWNER).status_code == 200
    assert client.get(PATH, headers=header).status_code == 200
    assert client.get(PATH, headers=header).status_code == 200
    assert client.get(PATH, headers=header).status_code == 429
    reads = client.app.state.external_reads
    assert client.portal.call(reads.keys.flush)
    usage = client.get(target + "/usage", headers=OWNER).json()
    assert sum(x["requests"] for x in usage) == 4
    assert sum(x["limited"] for x in usage) == 2
    assert token not in client.get(KEYS, headers=OWNER).text
    assert client.delete(target, headers=OWNER).status_code == 200
    assert client.get(PATH, headers=header).status_code == 401
    assert client.delete(target, headers=OWNER).status_code == 404

    async def audit():
        async with reads.engine.connect() as conn:
            rows = await conn.execute(text("SELECT action, actor FROM transport_keys.audit"))
            return sorted(rows.all())

    assert client.portal.call(audit) == [("change", "tester"), ("issue", "tester"), ("revoke", "tester")]


def test_history_etag_cannot_bypass_quota_or_revocation(guarded):
    url = "/v1/transport/fuel/statistics/history"
    token, key_id = issue(guarded, per_minute=2)
    auth = {POLICY.header: token}
    first = guarded.get(url, headers=auth)
    assert first.status_code == 200
    assert first.headers.get_list("cache-control") == ["private, no-store"]
    conditional = auth | {"If-None-Match": first.headers["etag"]}
    cached = guarded.get(url, headers=conditional)
    assert cached.status_code == 304 and cached.content == b""
    assert cached.headers.get_list("cache-control") == ["private, no-store"]

    limited = guarded.get(url, headers=conditional)
    assert limited.status_code == 429 and "etag" not in limited.headers
    assert limited.headers.get_list("cache-control") == ["private, no-store"]
    assert guarded.delete(f"{KEYS}/{key_id}", headers=OWNER).status_code == 200
    revoked = guarded.get(url, headers=conditional)
    assert revoked.status_code == 401 and "etag" not in revoked.headers
    assert revoked.headers.get_list("cache-control") == ["private, no-store"]


def test_browser_scope_duplicates_and_mixed_auth(guarded):
    client = guarded
    token, _ = issue(client, sites=[SITE], per_minute=None)
    auth = {POLICY.header: token}
    origin = {"origin": SITE}
    url = PATH + "?key=" + token
    assert client.get(url).status_code == 403
    assert client.get(url, headers={"origin": SITE + ".other.org"}).status_code == 403
    reply = client.get(url, headers=origin)
    assert reply.status_code == 200
    assert reply.headers["access-control-allow-origin"] == SITE
    assert "access-control-allow-origin" not in client.get(url, headers={"origin": "https://other.org"}).headers
    assert client.get(url, headers=origin | {"x-transport-map-client": "fuel"}).status_code == 401
    assert client.get(url, headers=auth | origin).status_code == 401
    assert client.get(url + "&key=", headers=origin).status_code == 401
    assert client.get(PATH, headers=[(POLICY.header, token), (POLICY.header, token)]).status_code == 401
    for name in (READ_PROOF, "x-transport-admin-token", "x-kor-travel-transport-service-token",
                 "x-kor-travel-transport-admin-proxy-secret", "authorization"):
        assert client.get(url, headers=origin | {name: "invalid"}).status_code == 401
    for path in ("/v1/transport/ev/stations", "/v1/airports", "/v1/dashboard/bootstrap", "/v1/transport/mobility/ev"):
        assert client.get(path, headers=auth | origin).status_code == 403
    for path in ("/v1/admin/settings", "/v1/service/exports/airports", "/v1/ops/metrics"):
        assert client.get(path, headers=auth | OWNER).status_code == 403
    assert client.post("/v1/transport/fuel/nearby", headers=auth | origin, json={}).status_code == 403
    assert client.get(url, headers=origin).headers["cache-control"] == "private, no-store"


def test_failed_refresh_never_reopens_revoked_key(guarded, monkeypatch):
    client = guarded
    assert client.get(KEYS, headers=OWNER | {"x-transport-admin-actor": ""}).status_code == 403
    token, key_id = issue(client)
    auth = {POLICY.header: token}
    assert client.get(PATH, headers=auth).status_code == 200

    async def unavailable():
        return False

    with monkeypatch.context() as patch:
        patch.setattr(client.app.state.external_reads.keys, "refresh", unavailable)
        assert client.delete(f"{KEYS}/{key_id}", headers=OWNER).status_code == 200
        assert client.get(PATH, headers=auth).status_code == 503
    assert client.get(PATH, headers=auth).status_code == 401


def test_map_credential_cannot_also_read_metrics(test_settings):
    test_settings.transport_ev_map_token_next = EV
    test_settings.transport_metrics_token = SecretStr(EV)
    with pytest.raises(ValueError, match="지표 토큰") as exc:
        create_app(test_settings)
    assert EV not in str(exc.value)


PARKING = "parking-only-test-" * 3
PARKING_NEXT = "next-parking-only-test-" * 2


def parking_headers(value):
    return {READ_PROOF: hmac.new(value.encode(), b"transport-parking-web-v1", hashlib.sha256).hexdigest()}


def test_parking_radar_calls_need_a_trusted_reader(guarded):
    """화면의 실제 조회 5종과 계산, 별도 원본 이력을 지도용·외부용 키에 열지 않는다."""
    client = guarded
    token, _ = issue(client, per_minute=None, per_day=None)
    proof = hmac.new(ADMIN.encode(), b"transport-admin-read-v1", hashlib.sha256).hexdigest()
    # 관리 BFF와 동일한 증명으로 합성 공항을 읽고, 실제 주차장 ID로 요금까지 계산한다.
    reader = {READ_PROOF: proof}
    bootstrap = client.get("/v1/dashboard/bootstrap", headers=reader)
    assert bootstrap.status_code == 200
    airport = next(row for row in bootstrap.json()["airports"] if row["code"] == "GMP")
    fee = {
        "airport_code": "GMP",
        "parking_lot_id": airport["parking_lots"][0]["id"],
        "vehicle_size": "small",
        "entry_at": "2026-04-24T09:00:00+09:00",
        "exit_at": "2026-04-24T11:00:00+09:00",
    }
    for method, path in (
        ("GET", "dashboard/bootstrap"),
        ("GET", "dashboard/bootstrap?airport_code=GMP"),
        ("GET", "admin/collector-status"),
        ("GET", "dashboard/analytics?airport_code=GMP"),
        ("GET", "flights/status?airport_code=GMP"),
        ("GET", "parking/analytics/timeseries?airport_code=GMP&days=7"),
        ("GET", "parking/history?airport_code=GMP"),
        ("GET", "parking/history?airport_code=GMP&limit=3"),
        ("POST", "fees/calculate"),
    ):
        url = "/v1/" + path
        body = fee if method == "POST" else None
        assert client.request(method, url, json=body, headers={"x-transport-listener": "public"}).status_code == 401
        assert client.request(method, url, json=body, headers={POLICY.header: token}).status_code == 403
        for other in (FUEL, EV):
            assert client.request(method, url, json=body, headers={READ_PROOF: other}).status_code == 401
        for value in (PARKING, PARKING_NEXT):
            web = client.request(method, url, json=body, headers=parking_headers(value))
            if path.startswith("parking/history"):
                assert web.status_code == 401
            else:
                assert web.status_code == 200
                if method == "POST":
                    assert web.json()["total_fee"] == 5700
        response = client.request(method, url, json=body, headers=reader)
        assert response.status_code == 200
        if method == "POST":
            assert response.json()["total_fee"] == 5700


def test_parking_reader_cannot_be_reused(guarded):
    header = parking_headers(PARKING)
    url = "/v1/dashboard/bootstrap"
    for extra in (
        {READ_PROOF: PARKING}, {"x-transport-map-client": "fuel"}, {"authorization": "invalid"},
        {"cookie": "__Host-kt-parking=ignored"}, {"x-kt-login-callback": "parking"},
        {"x-transport-admin-token": "invalid"}, {POLICY.header: "invalid"},
    ):
        assert guarded.get(url, headers=header | extra).status_code == 401
    assert guarded.get(url, headers=[*header.items(), *header.items()]).status_code == 401
    for path in (
        "dashboard/bootstrap?airport_code=GMP&airport_code=CJU",
        "dashboard/bootstrap?extra=1", "dashboard/%62ootstrap",
        "airports", "parking/current", "transport/features/places", "transport/ev/stations",
        "transport/fuel/stations", "transport/parking-lots",
    ):
        assert guarded.get("/v1/" + path, headers=header).status_code == 401
    assert guarded.post("/v1/transport/fuel/nearby", json={}, headers=header).status_code == 401
    assert guarded.get("/v1/admin/api-keys", headers=header).status_code in (401, 403, 404)
    assert guarded.head(url, headers=header).status_code == 405


def test_parking_web_secret_must_be_independent(test_settings):
    test_settings.transport_parking_web_token = PARKING
    test_settings.transport_fuel_map_token = PARKING
    with pytest.raises(ValueError) as exc:
        create_app(test_settings)
    assert PARKING not in str(exc.value)
