"""다른 앱과 관리 화면 서버가 이 API를 부를 때 쓰는 접근 키(공용 `kortravelcommon.service_tokens`).

지금 키와 다음 키(`…_NEXT`)를 함께 받으므로 부르는 앱과 동시에 배포하지 않고 키를 바꾼다. 다음 쪽 표시(cursor)도
이 키로 서명한다. 서명은 다음 키가 있으면 다음 키로 하고, 확인은 둘 다로 해 바꾸는 동안에도 이어 읽기가 끊기지 않는다.
"""

from __future__ import annotations

import hmac
from hashlib import sha256
from typing import TYPE_CHECKING

from kortravelcommon.service_tokens import ServiceKey, ServiceTokenUsage

if TYPE_CHECKING:
    from app.core.config import Settings

EXPORTS = "exports"
FUEL_REFRESH = "fuel-refresh"
ADMIN = "admin-write"
#: 어느 키로 들어왔는지 세는 지표. 프로세스마다 하나다.
USAGE = ServiceTokenUsage("transport", [EXPORTS])


def admin_read_proof(settings: Settings) -> str | None:
    token = getattr(settings, "transport_admin_write_token", None)
    return hmac.new(token.encode(), b"transport-admin-read-v1", sha256).hexdigest() if token else None


def parking_proof(token: str | None) -> str | None:
    return hmac.new(token.encode(), b"transport-parking-web-v1", sha256).hexdigest() if token else None


def read_secrets(settings: Settings) -> tuple[str, ...]:
    parking = (getattr(settings, "transport_parking_web_token", None),
               getattr(settings, "transport_parking_web_token_next", None))
    values = (*parking, *(parking_proof(key) for key in parking), admin_read_proof(settings), *(getattr(settings, name, None) for name in (
        "transport_fuel_map_token", "transport_fuel_map_token_next",
        "transport_ev_map_token", "transport_ev_map_token_next",
    )))
    return tuple(value for value in values if value)


def export_key(settings: Settings) -> ServiceKey:
    return ServiceKey(EXPORTS, settings.transport_service_export_token,
                      settings.transport_service_export_token_next, actor="service:transport-export")


def fuel_refresh_key(settings: Settings) -> ServiceKey:
    return ServiceKey(FUEL_REFRESH, settings.fuel_refresh_internal_token, actor="service:transport-ui")


def admin_key(settings: Settings) -> ServiceKey:
    """관리 화면 서버의 토큰. 요청마다의 확인은 `app.main`이 하고, 여기서는 기동 때의 확인에만 쓴다."""
    return ServiceKey(ADMIN, settings.transport_admin_write_token, actor="service:transport-admin-ui")


def cursor_keys(settings: Settings, namespace: str = "") -> tuple[bytes, ...]:
    """cursor 서명 키. 첫 값으로 서명하고 모든 값으로 확인한다."""
    tokens = (settings.transport_service_export_token_next, settings.transport_service_export_token)
    return tuple(sha256((namespace + token).encode()).digest() for token in tokens if token) or (
        sha256(namespace.encode()).digest(),
    )
