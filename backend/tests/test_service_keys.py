"""접근 키: 지금 키와 다음 키를 함께 받고, 바꾸는 동안 이어 읽기가 끊기지 않는다."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from kortravelcommon.testing.api_callers import MOUNT, assert_external_key_stays_outside

from app.core import service_keys
from app.core.ops_console import configured_secrets
from app.main import ADMIN_NOT_FOUND_DETAIL, PUBLIC_ADMIN_PATHS, create_app
from app.services.export_price_history import _decode_cursor, _encode_cursor

OLD, NEW, OTHER = "oLd7-" * 8, "nEw3-" * 8, "zQ81-" * 8
HEADER = "x-kor-travel-transport-service-token"
PATH = "/v1/service/exports/airports"
LOOPBACK = ("127.0.0.1", 50123)


def _rotating(settings, current, following=None):
    return settings.model_copy(update={"transport_service_export_token": current,
                                       "transport_service_export_token_next": following})


def _accepted(slot: str) -> int:
    prefix = f'transport_service_token_requests_total{{key="exports",slot="{slot}"}} '
    text = service_keys.USAGE.exposition().decode()
    return int(next(line.removeprefix(prefix) for line in text.splitlines() if line.startswith(prefix)))


def test_current_and_next_keys_are_both_accepted_and_counted(test_settings):
    before = _accepted("current"), _accepted("next")
    with TestClient(create_app(_rotating(test_settings, OLD, NEW)), client=LOOPBACK) as client:
        for token, status in ((OLD, 200), (NEW, 200), (OTHER, 404), ("", 404)):
            assert client.get(PATH, headers={HEADER: token}).status_code == status
        # 같은 헤더가 둘이면 맞는 값이 들어 있어도 받지 않는다.
        assert client.get(PATH, headers=[(HEADER, OLD), (HEADER, OLD)]).status_code == 404
    assert (_accepted("current"), _accepted("next")) == (before[0] + 1, before[1] + 1)


@pytest.mark.parametrize("namespace", ["", "native-fuel-history:"])
def test_cursors_survive_every_step_of_a_key_change(test_settings, namespace):
    steps = [service_keys.cursor_keys(_rotating(test_settings, *pair), namespace)
             for pair in ((OLD, None), (OLD, NEW), (NEW, NEW), (NEW, None))]
    value = {"v": 1, "after": 3}
    for signed, read in zip(steps, steps[1:], strict=False):
        cursor = _encode_cursor(value, signed)
        assert _decode_cursor(cursor, signed) == _decode_cursor(cursor, read) == value
    # 다음 키가 있으면 그 키로 서명한다. 그래서 다음 키를 넣은 뒤에는 되돌려도 읽는다.
    for signed, read in zip(steps[1:], steps[2:], strict=False):
        assert _decode_cursor(_encode_cursor(value, read), signed) == value
    with pytest.raises(HTTPException):
        _decode_cursor(_encode_cursor(value, steps[0]), steps[-1])


@pytest.mark.parametrize("overrides", [
    {"transport_service_export_token": "sh0rt-key"},
    {"transport_service_export_token": OLD, "transport_service_export_token_next": "change-me-" * 4},
    {"fuel_refresh_internal_token": "sh0rt-key"},
    {"transport_admin_write_token": "sh0rt-key"},
    {"transport_admin_write_token": "change-me-" * 4},
    {"transport_service_export_token": OLD, "transport_admin_write_token": OLD},
    {"fuel_refresh_internal_token": OLD, "transport_admin_write_token": OLD},
    {"transport_service_export_token": OLD, "fuel_refresh_internal_token": OLD},
    {"transport_ev_map_token": OLD, "transport_fuel_map_token_next": OLD},
    {"transport_service_export_token": OLD, "transport_ev_map_token_next": OLD},
    {"transport_service_export_token": OLD, "transport_service_export_token_next": NEW,
     "fuel_refresh_internal_token": NEW},
])
def test_unusable_or_shared_keys_stop_the_app_without_showing_them(test_settings, overrides):
    with pytest.raises(ValueError, match="서비스 토큰") as failure:
        create_app(test_settings.model_copy(update=overrides))
    assert not any(value in str(failure.value) for value in overrides.values())


def test_next_key_is_hidden_from_operator_screens(test_settings):
    assert NEW in configured_secrets(_rotating(test_settings, OLD, NEW))
    settings = test_settings.model_copy(update={"transport_ev_map_token_next": NEW})
    assert NEW in configured_secrets(settings)
    assert NEW not in repr(settings)


class _RefusalClient:
    """이 앱은 관리와 내보내기 경로의 거절을 정해진 문구의 404로 낸다. 그 문구만 거절(401)로 읽는다.

    처리기가 실행됐는지는 공용 검사가 응답과 따로 본다.
    """

    def __init__(self, client: TestClient, details: set[str]) -> None:
        self._client, self._details = client, details
        self.websocket_connect = client.websocket_connect

    def request(self, method: str, url: str, **options):
        response = self._client.request(method, url, **options)
        if response.status_code == 404 and response.json().get("detail") in self._details:
            response.status_code = 401
        return response


def test_a_foreign_key_opens_no_internal_route(test_settings):
    settings = _rotating(test_settings, OLD, NEW).model_copy(update={
        "transport_admin_write_token": "aDm5-" * 8, "fuel_refresh_internal_token": "fUe1-" * 8,
        "opinet_browser_enabled": True, "fuel_refresh_daily_limit": 1,
    })

    def public(method: str, path: str) -> bool:
        return method == MOUNT or path in PUBLIC_ADMIN_PATHS or not path.startswith(("/v1/service/", "/v1/internal/", "/v1/admin/",
                                                       "/v1/transport/admin/", "/v1/ops/"))

    with TestClient(create_app(settings), client=LOOPBACK) as client:
        assert assert_external_key_stays_outside(
            _RefusalClient(client, {ADMIN_NOT_FOUND_DETAIL, "Not Found"}), client.app, OTHER, public=public,
            carriers=[HEADER, "X-Transport-Admin-Token", "X-Transport-Admin-Roles", "X-Api-Key"],
            queries=["key"],
        ) > 100
