"""관리자 설정(provider 키 덮어쓰기·로그인 기록) 회귀 테스트.

- 실효 키 = DB 값이 있으면 그 값, 없으면 env. 빈 값 PATCH는 기존 값을 유지하고, clear는 env로 되돌린다.
- 같은 `Settings` 객체를 잡은 소비자는 재시작 없이 새 값을 본다(API는 PATCH 직후 즉시).
- 응답·감사에는 원문이 없다(`hint`·`***`). 관리자 토큰이 없거나 틀리면 경로 자체가 404다(fail-closed).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import Settings
from app.main import create_app
from app.models import RuntimeSettingAudit
from app.services import runtime_settings
from app.services.holidays import KasiHolidayClient

TOKEN = "a" * 40
HEADERS = {"x-transport-admin-token": TOKEN, "x-transport-admin-actor": "ops-admin"}
ENV_PUBLIC_KEY = "env-public-key-0001"
DB_HIGHWAY_KEY = "db-highway-key-9876"


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "database_url": f"sqlite+aiosqlite:///{tmp_path / 'settings.sqlite3'}",
        "seed_sample_data": False,
        "enable_scheduler": False,
        "data_go_kr_service_key": None,
        "use_sample_client_when_no_key": True,
        "airport_codes_csv": "GMP",
        "transport_admin_write_token": TOKEN,
        "ops_telemetry_enabled": False,
    }
    values.update(overrides)
    return Settings(**values)


def _statuses(response) -> dict[str, dict]:
    assert response.status_code == 200, response.text
    return {item["key"]: item for item in response.json()["provider_keys"]}


# --- 적용 규칙(단위) -------------------------------------------------------------------------------


def test_db_value_overrides_env_and_falls_back_when_removed() -> None:
    settings = Settings(database_url="sqlite+aiosqlite://", kex_ex_api_key="env-highway-key",
                        openai_api_key=None)

    changed = runtime_settings.apply_overrides(settings, {"kex_ex_api_key": DB_HIGHWAY_KEY,
                                                          "openai_api_key": "sk-db-openai-key",
                                                          "not_allowed": "ignored-value"})
    assert changed == {"kex_ex_api_key", "openai_api_key"}
    assert settings.kex_ex_api_key == DB_HIGHWAY_KEY
    assert isinstance(settings.openai_api_key, SecretStr)
    assert settings.openai_api_key.get_secret_value() == "sk-db-openai-key"
    assert not hasattr(settings, "not_allowed")

    # 같은 값이면 바뀐 것이 없다. DB 값이 지워지면 env 원래 값으로 돌아간다.
    assert runtime_settings.apply_overrides(settings, {"kex_ex_api_key": DB_HIGHWAY_KEY,
                                                       "openai_api_key": "sk-db-openai-key"}) == set()
    assert runtime_settings.apply_overrides(settings, {}) == {"kex_ex_api_key", "openai_api_key"}
    assert settings.kex_ex_api_key == "env-highway-key"
    assert settings.openai_api_key is None
    # 가림 목록에는 env 원래 값이 남는다.
    assert "env-highway-key" in runtime_settings.secret_values(settings)


def test_normalize_update_blank_keeps_and_rejects_unknown_or_malformed() -> None:
    writes, clear = runtime_settings.normalize_update(
        {"kex_ex_api_key": "  ", "kric_service_key": None, "vworld_api_key": " vworld-key-1234 "}, ["kakao_rest_api_key"],
    )
    assert writes == {"vworld_api_key": "vworld-key-1234"}
    assert clear == ["kakao_rest_api_key"]
    for values, clear_keys in (
        ({"transport_admin_write_token": "x" * 40}, []),
        ({}, ["database_url"]),
        ({"kex_ex_api_key": "has space inside"}, []),
        ({"kex_ex_api_key": "short"}, []),
        ({"kex_ex_api_key": "valid-key-12345"}, ["kex_ex_api_key"]),
    ):
        with pytest.raises(runtime_settings.InvalidSettingsUpdate):
            runtime_settings.normalize_update(values, clear_keys)


def test_secret_hint_masks() -> None:
    assert runtime_settings.secret_hint(None) is None
    assert runtime_settings.secret_hint("   ") is None
    assert runtime_settings.secret_hint("short-key-1") is None  # 12자 미만은 힌트 없음(common 1.7.0)
    assert runtime_settings.secret_hint("abcdefgh1234") == "1234"
    assert runtime_settings.secret_hint("abcdefghijkl1234") == "1234"


def test_refresh_sync_uses_ttl_and_keeps_last_value_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(database_url="postgresql+asyncpg://unused@127.0.0.1:1/unused", kric_service_key="env-kric-key")
    calls: list[str] = []

    async def loader(target: Settings) -> set[str]:
        calls.append("load")
        target._provider_key_state.checked_at = runtime_settings.time.monotonic()
        return runtime_settings.apply_overrides(target, {"kric_service_key": "db-kric-key-0001"})

    assert runtime_settings.refresh_sync(settings, loader=loader) is settings
    assert settings.kric_service_key == "db-kric-key-0001"
    runtime_settings.refresh_sync(settings, loader=loader)  # TTL 안 — 다시 읽지 않는다
    assert calls == ["load"]

    async def failing(_target: Settings) -> set[str]:
        raise ConnectionError("db down")

    settings._provider_key_state.checked_at = None
    runtime_settings.refresh_sync(settings, loader=failing)
    assert settings.kric_service_key == "db-kric-key-0001"  # 실패하면 마지막 값을 유지한다

    # 실행 중인 event loop 안에서는 막지 않고 그대로 돌려준다.
    settings._provider_key_state.checked_at = None

    async def inside_loop() -> None:
        runtime_settings.refresh_sync(settings, loader=loader)

    asyncio.run(inside_loop())
    assert calls == ["load"]


def test_refresh_sync_skips_non_postgres_without_loader(tmp_path: Path) -> None:
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'never.sqlite3'}", kex_ex_api_key="env-key-1")
    runtime_settings.refresh_sync(settings)
    assert settings.kex_ex_api_key == "env-key-1"
    assert not (tmp_path / "never.sqlite3").exists()


# --- API -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("token, headers", [
    (None, HEADERS),
    ("short-token", {"x-transport-admin-token": "short-token"}),
    (TOKEN, {}),
    (TOKEN, {"x-transport-admin-token": "b" * 40}),
])
def test_settings_routes_fail_closed(tmp_path: Path, token: str | None, headers: dict[str, str]) -> None:
    with TestClient(create_app(_settings(tmp_path, transport_admin_write_token=token))) as client:
        for method, path, body in (
            ("GET", "/v1/admin/settings", None),
            ("PATCH", "/v1/admin/settings", {"provider_keys": {"kex_ex_api_key": DB_HIGHWAY_KEY}}),
            ("GET", "/v1/admin/auth-events", None),
            ("POST", "/v1/admin/auth-events", {"type": "login", "outcome": "success"}),
        ):
            response = client.request(method, path, headers=headers, json=body)
            assert response.status_code == 404, (method, path, response.text)
        app_settings = client.app.state.settings
        assert app_settings.kex_ex_api_key is None


def _seed_overrides(client: TestClient, values: dict[str, str], actor: str = "ops-admin") -> None:
    """DB 덮어쓰기 행을 시험에서 직접 만든다. 공개 쓰기 경로(PATCH)는 공용 암호화 전까지 막혀 있다 —
    이 시험들은 조회·적용 경로(후속 공용 암호화 저장소가 같은 행을 채운다)를 검증한다."""
    from app.core.time_utils import now_utc
    from app.models import RuntimeSetting

    async def seed() -> None:
        async with client.app.state.session_factory() as session:
            for key, value in values.items():
                session.add(RuntimeSetting(key=key, value=value, updated_at=now_utc(), updated_by=actor))
            await session.commit()

    client.portal.call(seed)


def _setting_rows(client: TestClient) -> list:
    from app.models import RuntimeSetting

    async def read() -> list:
        async with client.app.state.session_factory() as session:
            return list((await session.scalars(select(RuntimeSetting))).all())

    return client.portal.call(read)


def _audits(client: TestClient) -> list[RuntimeSettingAudit]:
    async def read() -> list[RuntimeSettingAudit]:
        async with client.app.state.session_factory() as session:
            return list((await session.scalars(select(RuntimeSettingAudit).order_by(RuntimeSettingAudit.id))).all())

    return client.portal.call(read)


def test_key_writes_are_disabled_until_common_secrets(tmp_path: Path) -> None:
    """공용 암호화(`kortravelcommon.secrets`) 전까지 provider 키 저장은 503 `SECRET_KEY_MISSING`이고 아무것도 쓰지 않는다."""
    settings = _settings(tmp_path, data_go_kr_service_key=ENV_PUBLIC_KEY)
    with TestClient(create_app(settings)) as client:
        body = client.get("/v1/admin/settings", headers=HEADERS).json()
        assert body["writable"] is False
        response = client.patch("/v1/admin/settings", headers=HEADERS, json={
            "provider_keys": {"kex_ex_api_key": DB_HIGHWAY_KEY, "data_go_kr_service_key": "db-public-key-5555"},
        })
        assert response.status_code == 503
        assert response.json()["code"] == "SECRET_KEY_MISSING"
        assert DB_HIGHWAY_KEY not in response.text and "db-public-key-5555" not in response.text
        # 표·감사 어디에도 남지 않고 실효 키도 바뀌지 않는다.
        assert _setting_rows(client) == []
        assert _audits(client) == []
        assert settings.kex_ex_api_key is None and settings.data_go_kr_service_key == ENV_PUBLIC_KEY

        # 서비스 함수 수준에서도 막힌다(다른 호출자가 평문을 쓸 수 없다).
        async def direct() -> None:
            async with client.app.state.session_factory() as session:
                await runtime_settings.update_provider_keys(
                    session, writes={"kex_ex_api_key": DB_HIGHWAY_KEY}, clear=[], actor="pytest")

        with pytest.raises(runtime_settings.SecretWritesDisabled):
            client.portal.call(direct)
        assert _setting_rows(client) == []


def test_db_override_applies_immediately_and_clear_is_audited(tmp_path: Path) -> None:
    settings = _settings(tmp_path, data_go_kr_service_key=ENV_PUBLIC_KEY)
    with TestClient(create_app(settings)) as client:
        initial = _statuses(client.get("/v1/admin/settings", headers=HEADERS))
        assert [key.name for key in runtime_settings.PROVIDER_KEYS] == list(initial)
        assert initial["data_go_kr_service_key"]["source"] == "env"
        assert initial["data_go_kr_service_key"]["status"] == {"configured": True, "hint": "0001"}
        assert initial["kex_ex_api_key"]["source"] == "none"
        assert initial["kex_ex_api_key"]["status"] == {"configured": False, "hint": None}
        assert initial["kex_ex_api_key"]["env_var"] == "KEX_EX_API_KEY"

        _seed_overrides(client, {"kex_ex_api_key": DB_HIGHWAY_KEY, "data_go_kr_service_key": "db-public-key-5555"})
        # 저장 없는 PATCH(빈 값 = 유지)도 즉시 다시 읽는다.
        response = client.patch("/v1/admin/settings", headers=HEADERS, json={"provider_keys": {"kex_ex_api_key": ""}})
        updated = _statuses(response)
        assert DB_HIGHWAY_KEY not in response.text and "db-public-key-5555" not in response.text
        assert updated["kex_ex_api_key"]["source"] == "db"
        assert updated["kex_ex_api_key"]["status"] == {"configured": True, "hint": "9876"}
        assert updated["kex_ex_api_key"]["updated_by"] == "ops-admin"
        assert updated["kex_ex_api_key"]["updated_at"].endswith("Z")
        # 재시작 없이 같은 Settings 객체를 읽는 소비자가 새 값을 본다.
        assert settings.kex_ex_api_key == DB_HIGHWAY_KEY
        assert settings.data_go_kr_service_key == "db-public-key-5555"

        # clear는 env로 되돌린다.
        kept = _statuses(client.patch("/v1/admin/settings", headers=HEADERS,
                                      json={"clear_provider_keys": ["data_go_kr_service_key"]}))
        assert kept["kex_ex_api_key"]["source"] == "db"
        assert kept["data_go_kr_service_key"]["source"] == "env"
        assert kept["data_go_kr_service_key"]["updated_at"] is None
        assert settings.data_go_kr_service_key == ENV_PUBLIC_KEY

        # 허용 목록 밖의 키는 아무것도 쓰지 않고 422다.
        rejected = client.patch("/v1/admin/settings", headers=HEADERS, json={
            "provider_keys": {"transport_admin_write_token": "x" * 40},
        })
        assert rejected.status_code == 422

        rows = _audits(client)
        assert [row.payload for row in rows] == [{"provider_keys": {}, "cleared": ["data_go_kr_service_key"]}]
        assert all(row.actor == "ops-admin" for row in rows)


def test_db_value_is_loaded_at_startup_and_public_key_transition_rebuilds_clients(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        assert client.app.state.collection_service.client_mode == "sample"
        before = client.app.state.holiday_service
        _seed_overrides(client, {"data_go_kr_service_key": "db-public-key-7777"})
        assert client.patch("/v1/admin/settings", headers=HEADERS, json={}).status_code == 200
        # 키가 없다가 생기면 sample/실제 client를 생성 때 고르는 서비스를 다시 만든다.
        assert client.app.state.holiday_service is not before
        assert isinstance(client.app.state.holiday_service.client, KasiHolidayClient)
        assert client.app.state.collection_service.client_mode == "live"

    # 새 프로세스(같은 DB, env에는 키 없음)는 기동 때 DB 값을 적용한다.
    restarted = _settings(tmp_path)
    with TestClient(create_app(restarted)) as client:
        assert restarted.data_go_kr_service_key == "db-public-key-7777"
        assert client.app.state.collection_service.client_mode == "live"


def test_auth_events_record_and_page_newest_first(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        bodies = [
            {"type": "login", "outcome": "failure", "username": "admin", "reason": "invalid_credentials",
             "client": "203.0.113.7"},
            {"type": "login", "outcome": "success", "username": "admin", "client": "203.0.113.7"},
            {"type": "logout", "outcome": "success", "username": "admin"},
        ]
        for body in bodies:
            created = client.post("/v1/admin/auth-events", headers=HEADERS, json=body)
            assert created.status_code == 201, created.text
            assert created.json()["at"].endswith("Z")
            assert isinstance(created.json()["id"], str)

        first = client.get("/v1/admin/auth-events", headers=HEADERS, params={"limit": 2})
        assert first.status_code == 200
        page = first.json()
        assert [(item["type"], item["outcome"]) for item in page["items"]] == [("logout", "success"),
                                                                                ("login", "success")]
        assert page["items"][0]["reason"] is None and page["items"][0]["client"] is None
        second = client.get("/v1/admin/auth-events", headers=HEADERS,
                            params={"limit": 2, "before_id": page["next_before_id"]}).json()
        assert [item["reason"] for item in second["items"]] == ["invalid_credentials"]
        assert second["items"][0]["client"] == "203.0.113.7"
        assert second["next_before_id"] is None

        for invalid in (
            {"type": "signup", "outcome": "success"},
            {"type": "login", "outcome": "maybe"},
            {"type": "login", "outcome": "failure", "reason": "Bad Reason!"},
            {"type": "login", "outcome": "failure", "username": "a\nb"},
            {"type": "login", "outcome": "success", "at": "2026-01-01T00:00:00Z"},
        ):
            assert client.post("/v1/admin/auth-events", headers=HEADERS, json=invalid).status_code == 422, invalid


def test_refresh_sync_reads_postgres_override(test_settings: Settings) -> None:
    """Dagster op 경로(`refresh_sync` 기본 loader)는 PostgreSQL의 DB 값을 실제로 읽는다(CI PostgreSQL에서만)."""
    if not test_settings.database_url.startswith("postgresql"):
        pytest.skip("PostgreSQL TEST_DATABASE_URL에서만 실행한다")
    from app.db.session import create_engine_and_session_factory, init_database

    async def seed() -> None:
        engine, factory = create_engine_and_session_factory(test_settings.database_url)
        try:
            await init_database(engine)
            async with factory() as session:
                from app.core.time_utils import now_utc
                from app.models import RuntimeSetting

                session.add(RuntimeSetting(key="kric_service_key", value="db-kric-key-4321", updated_at=now_utc(),
                                           updated_by="pytest"))
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(seed())
    collector = Settings(database_url=test_settings.database_url, kric_service_key="env-kric-key")
    runtime_settings.refresh_sync(collector)
    assert collector.kric_service_key == "db-kric-key-4321"


def test_secret_values_remember_rotated_keys() -> None:
    settings = Settings(database_url="sqlite+aiosqlite://", kex_ex_api_key="env-highway-key")
    runtime_settings.apply_overrides(settings, {"kex_ex_api_key": "db-highway-key-old"})
    runtime_settings.apply_overrides(settings, {"kex_ex_api_key": "db-highway-key-new"})
    runtime_settings.apply_overrides(settings, {})
    # 교체로 물러난 키를 쥔 client가 남아 있을 수 있으므로 계속 가린다.
    assert {"env-highway-key", "db-highway-key-old", "db-highway-key-new"} <= set(runtime_settings.secret_values(settings))


def test_key_rotation_rebuilds_transport_service_and_decodes_actor(tmp_path: Path) -> None:
    settings = _settings(tmp_path, kex_ex_api_key="env-highway-key-1")
    with TestClient(create_app(settings)) as client:
        before = client.app.state.transport_collection_service
        headers = {**HEADERS, "x-transport-admin-actor": "%EA%B4%80%EB%A6%AC%EC%9E%90"}
        # 관리 BFF는 한글 행위자 이름을 퍼센트 인코딩해 싣는다.
        assert client.get("/v1/admin/me", headers=headers).json()["actor"] == "관리자"
        _seed_overrides(client, {"kex_ex_api_key": DB_HIGHWAY_KEY})
        assert client.patch("/v1/admin/settings", headers=headers, json={}).status_code == 200
        assert settings.kex_ex_api_key == DB_HIGHWAY_KEY
        # 고속도로·유가 provider는 생성 때 키를 잡으므로 새 키로 다시 만든다(옛 것은 유예 뒤 닫는다).
        assert client.app.state.transport_collection_service is not before
        assert [close.__self__ for close in client.app.state.retired_services.values()] == [before]


def test_auth_event_retention_prunes_old_rows(tmp_path: Path) -> None:
    from datetime import timedelta

    from app.core.time_utils import now_utc
    from app.models import AdminAuthEvent

    with TestClient(create_app(_settings(tmp_path, admin_auth_event_retention_days=30))) as client:
        async def seed_old() -> None:
            async with client.app.state.session_factory() as session:
                session.add(AdminAuthEvent(at=now_utc() - timedelta(days=31), event_type="login", outcome="success"))
                session.add(AdminAuthEvent(at=now_utc() - timedelta(days=29), event_type="logout", outcome="success"))
                await session.commit()

        client.portal.call(seed_old)
        assert client.post("/v1/admin/auth-events", headers=HEADERS,
                           json={"type": "login", "outcome": "failure", "reason": "invalid_credentials"}).status_code == 201
        items = client.get("/v1/admin/auth-events", headers=HEADERS).json()["items"]
        assert [(item["type"], item["outcome"]) for item in items] == [("login", "failure"), ("logout", "success")]


def test_settings_serialization_and_dagster_secret_forms_cover_db_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.dagster import definitions as dagster_definitions

    settings = Settings(database_url="sqlite+aiosqlite://", scheduler_mode="dagster", openai_api_key="sk-openai-secret-123")
    runtime_settings.apply_overrides(settings, {"kex_ex_api_key": "db-decrypted-kex-key-7777"})
    assert "sk-openai-secret-123" not in repr(settings)
    monkeypatch.setattr(dagster_definitions, "get_settings", lambda: settings)
    assert "db-decrypted-kex-key-7777" in dagster_definitions._secret_forms()
