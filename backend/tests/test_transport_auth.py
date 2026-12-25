"""관리 토큰의 바이트 경계와 실제 피어 판정 회귀 검사."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.admin_headers import canonical
from app.core.ops_console import admin_token_matches, trust_request_id
from app.main import create_app
from app.services.place_map_admission import ADMIN, PUBLIC, PlaceMapGate, admin_lane_proof


@pytest.mark.parametrize("token,accepted", [
    ("a" * 31, False),
    ("a" * 32, True),
    ("é" * 15, False),
    ("é" * 16, True),
])
def test_admin_and_request_id_use_the_same_utf8_byte_limit(token: str, accepted: bool) -> None:
    trusted = trust_request_id(SimpleNamespace(transport_admin_write_token=token))
    header = b"X-Transport-Admin-Token"
    assert admin_token_matches(token, token) is accepted
    assert trusted({"headers": [(header, token.encode("latin-1"))]}) is accepted
    assert not admin_token_matches(token, None)
    assert not admin_token_matches(token, token + " ")
    assert not trusted({"headers": [(b"x-transport-actor", token.encode("latin-1"))]})
    assert not trusted({"headers": [(header, b"wrong"), (header, token.encode("latin-1"))]})


def test_admin_lane_checks_direct_loopback_and_preserves_empty_forwarding_markers() -> None:
    token = "é" * 16
    proof = admin_lane_proof(token)
    assert proof is not None
    gate = PlaceMapGate(admin_token=token)
    headers = {"x-transport-places-lane": proof.decode("ascii")}
    assert gate.lane_for(headers, "127.0.0.2") == ADMIN
    assert gate.lane_for(headers, "::1") == ADMIN
    assert gate.lane_for(headers, "127.0.0.1:80") == PUBLIC
    for name in ("forwarded", "x-forwarded-for", "x-transport-listener"):
        assert gate.lane_for({**headers, name: ""}, "::1") == PUBLIC


NEW = "X-Kor-Travel-Transport-"
PAIRS = {NEW + "Admin-Proxy-Secret": "x-transport-admin-token", NEW + "Actor": "x-transport-admin-actor",
         NEW + "Actor-Name": "x-transport-admin-actor-name", NEW + "Roles": "x-transport-admin-roles"}


def _read(headers):
    return dict(canonical([(name.encode(), value.encode()) for name, value in headers.items()]))


def test_either_name_reaches_the_app_and_a_mismatch_drops_the_token() -> None:
    values = dict(zip(PAIRS, ("t" * 32, "a", "b", "admin"), strict=True))
    wanted = {old.encode(): values[new].encode() for new, old in PAIRS.items()}
    old = {PAIRS[new]: value for new, value in values.items()}
    assert _read(values) == _read({**values, **old}) == wanted
    assert _read({name.upper(): value for name, value in values.items()}) == wanted
    assert _read(old) == wanted
    for new, name in PAIRS.items():
        assert _read({**values, **old, name: "other"})[b"x-transport-admin-token"] == b"", new
    # 한쪽만 온 이름은 그대로 옮긴다.
    assert _read({**old, NEW + "Roles": "admin"}) == wanted


@pytest.mark.parametrize("path", ["/v1/admin/settings", "/v1/ops/capabilities"])
def test_new_admin_header_names_work_end_to_end(test_settings, path) -> None:
    token = "aDm5-" * 8
    settings = test_settings.model_copy(update={"transport_admin_write_token": token, "transport_admin_roles_required": True})
    with TestClient(create_app(settings)) as client:
        def status(**headers):
            return client.get(path, headers={NEW + name.replace("_", "-"): value for name, value in headers.items()}).status_code

        assert status(Admin_Proxy_Secret=token, Roles="admin") == 200
        assert status(Admin_Proxy_Secret=token) == 403
        assert status(Admin_Proxy_Secret="z" * 40, Roles="admin") == status(Roles="admin") == 404
        both = {NEW + "Admin-Proxy-Secret": token, NEW + "Roles": "admin", "x-transport-admin-token": token}
        assert client.get(path, headers=both).status_code == 200
        refused = client.get(path, headers={**both, "x-transport-admin-roles": "viewer"})
        missing = client.get(path)
        assert refused.status_code == 404
        assert {**refused.json(), "request_id": ""} == {**missing.json(), "request_id": ""}
