"""관리 헤더의 새 이름과 옛 이름을 함께 받는다(공용 OpenAPI 규약 M8.1).

관리 BFF는 두 이름을 같은 값으로 보낸다. 안쪽 코드는 옛 이름만 읽으므로, 들어오는 한 곳에서 새 이름을 옛 이름으로 옮긴다.
어느 한 쌍이라도 두 값이 다르면 관리자 토큰을 비운다. 그러면 토큰이 없을 때와 같은 응답이 나간다.
"""

from __future__ import annotations

from typing import Any

PROXY_SECRET_HEADER = "X-Kor-Travel-Transport-Admin-Proxy-Secret"
_TOKEN = b"x-transport-admin-token"
#: 새 이름 → 안쪽에서 읽는 옛 이름.
_NAMES = {
    PROXY_SECRET_HEADER.lower().encode(): _TOKEN,
    b"x-kor-travel-transport-actor": b"x-transport-admin-actor",
    b"x-kor-travel-transport-actor-name": b"x-transport-admin-actor-name",
    b"x-kor-travel-transport-roles": b"x-transport-admin-roles",
}


def canonical(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    given: dict[bytes, list[bytes]] = {}
    for name, value in headers:
        given.setdefault(name.lower(), []).append(value)
    if not given.keys() & _NAMES.keys():
        return headers
    kept = [(name, value) for name, value in headers if name.lower() not in _NAMES]
    conflict = False
    for new, old in _NAMES.items():
        if new not in given:
            continue
        if old not in given:
            kept += [(old, value) for value in given[new]]
        elif given[new] != given[old]:
            conflict = True
    if conflict:
        # 이름은 남긴다. 관리자 토큰과 다른 인증을 함께 보냈는지 보는 곳이 있다.
        kept = [*((name, value) for name, value in kept if name.lower() != _TOKEN), (_TOKEN, b"")]
    return kept


class AdminHeaderNamesMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in {"http", "websocket"}:
            headers = list(scope.get("headers") or ())
            renamed = canonical(headers)
            if renamed is not headers:
                scope = {**scope, "headers": renamed}
        await self.app(scope, receive, send)
