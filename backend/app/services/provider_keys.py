"""관리 화면에서 바꾸는 외부 API 키. 저장, 암호화, 다시 읽기는 `kortravelcommon.provider_keys`가 한다.

DB에 저장한 값이 환경 설정보다 우선한다. 저장한 값을 읽지 못하면 환경 설정이나 표본 자료로 대신하지 않는다.
수집 코드는 아직 `Settings`의 필드를 읽으므로 공용 저장소가 실효 값을 같은 필드에 넣어 준다(`bind_settings`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kortravelcommon.provider_keys import (
    PROVIDER_KEYS_NOT_LOADED,
    AsyncProviderKeys,
    ProviderKey,
    ProviderKeyChange,
    ProviderKeys,
    ProviderKeyUnavailable,
    provider_key_table,
)
from kortravelcommon.secrets import SecretCipher, credential_key_env_name
from kortravelcommon.settings import REDACTED
from sqlalchemy import insert
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.config import Settings
from app.core.time_utils import now_utc
from app.db.session import create_sync_engine
from app.models import Base, RuntimeSettingAudit

#: 화면 순서의 허용 목록. `PUBLIC_PARKING_SERVICE_KEY`는 읽는 수집기가 없고, 브라우저에 실리는 VWorld 키는 비밀이 아니어서 뺐다.
#: OpenAI 키의 환경 변수는 Dagster에만 있다.
KEYS = (
    ProviderKey("data_go_kr_service_key",
                "공공데이터포털 공통 서비스 키 — 공항 주차·비행편·공휴일·TAGO 버스·철도·해운·휴게소 기준정보",
                "DATA_GO_KR_SERVICE_KEY"),
    ProviderKey("kex_ex_api_key", "한국도로공사 고속도로 공공데이터 키 — 소통·돌발·휴게소 먹거리·휴게소 유가", "KEX_EX_API_KEY"),
    ProviderKey("kric_service_key", "철도산업정보센터(KRIC) 키 — 도시철도 예정 시간표", "KRIC_SERVICE_KEY"),
    ProviderKey("vworld_api_key", "VWorld 키 — 항구·버스터미널 위치, 주소 보강", "VWORLD_API_KEY"),
    ProviderKey("kakao_rest_api_key", "카카오 로컬 REST 키 — 장소 위치·주소 보강", "KAKAO_REST_API_KEY"),
    ProviderKey("openai_api_key", "OpenAI 키 — 휴게소 추천 메뉴 월간 작업", "OPENAI_API_KEY", env_visible=False),
)
KEY_ENV = credential_key_env_name("TRANSPORT_")


def _audit(changes: tuple[ProviderKeyChange, ...]) -> Any:
    def names(action: str) -> list[str]:
        return [item.name for item in changes if item.action == action]

    rotated = names("rotate")
    payload = {"rotated": rotated} if rotated else {
        "provider_keys": dict.fromkeys(names("set"), REDACTED), "cleared": names("clear")}
    return insert(RuntimeSettingAudit).values(
        at=now_utc(), actor=changes[0].actor, action="settings.rotate" if rotated else "settings.update", payload=payload)


async def _record(connection: AsyncConnection, changes: tuple[ProviderKeyChange, ...]) -> None:
    await connection.execute(_audit(changes))


def _record_sync(connection: Connection, changes: tuple[ProviderKeyChange, ...]) -> None:
    connection.execute(_audit(changes))


def _attach(settings: Settings, kind: type, engine: Any, **options: Any) -> Any:
    secret = settings.transport_credential_encryption_key
    keys = kind(
        engine, provider_key_table(Base.metadata), KEYS, environment=lambda name: getattr(settings, name),
        cipher=SecretCipher.from_value(secret.get_secret_value() if secret else None, required=False, env_name=KEY_ENV),
        key_env=KEY_ENV, **options)
    keys.bind_settings(settings, secret_fields=("openai_api_key",))
    settings._provider_keys = keys
    return keys


def api_keys(engine: AsyncEngine, settings: Settings, *, on_change: Callable[[frozenset[str]], None]) -> AsyncProviderKeys:
    """API 프로세스의 저장소."""
    return _attach(settings, AsyncProviderKeys, engine, audit=_record, on_change=on_change)


def worker_keys(settings: Settings) -> ProviderKeys:
    """Dagster와 명령줄의 저장소. 설정 객체마다 하나를 쓴다."""
    return settings._provider_keys or _attach(
        settings, ProviderKeys, create_sync_engine(settings.database_url), audit=_record_sync)


def refresh_worker_keys(settings: Settings) -> Settings:
    """작업을 시작할 때 키를 다시 읽는다. 한 번도 읽지 못했으면 `ProviderKeyUnavailable`이다.

    PostgreSQL이 아니거나 시험용 대역이면 그대로 돌려준다.
    """
    if isinstance(settings, Settings) and settings.database_url.startswith("postgres"):
        keys = worker_keys(settings)
        keys.refresh()
        if not keys.loaded:
            raise ProviderKeyUnavailable(KEYS[0].name, PROVIDER_KEYS_NOT_LOADED)
    return settings


def _keys(settings: Settings) -> ProviderKeys | AsyncProviderKeys | None:
    return settings._provider_keys if isinstance(settings, Settings) else None


def secret_values(settings: Settings) -> tuple[str, ...]:
    """로그에서 가릴 값: 환경 설정의 키와 이 프로세스가 읽은 키 모두."""
    keys = _keys(settings)
    return keys.secret_values() if keys else ()


def withheld(settings: Settings) -> bool:
    """읽을 수 없는 키가 하나라도 있는가. 이때 빈 키는 "설정 없음"이 아니므로 표본 자료를 쓰지 않는다."""
    keys = _keys(settings)
    return keys is not None and bool(keys.blocked())


def sample_clients_allowed(settings: Settings) -> bool:
    """키가 없을 때 표본 자료를 써도 되는가."""
    return bool(settings.use_sample_client_when_no_key) and not withheld(settings)


if __name__ == "__main__":  # `python -m app.services.provider_keys status|rotate|clear`
    from kortravelcommon.provider_keys.cli import main

    from app.core.config import get_settings

    raise SystemExit(main(worker_keys(get_settings())))
