"""오류 본문에 `request_id`와 `errors[]`를 더한다(공용 OpenAPI 규약 M3).

problem+json을 만드는 곳이 여럿이라(예외 handler, 관리자 문지기, export 응답) 응답이 나가는 한 곳에서 더한다.
이미 있는 필드는 바꾸지 않는다. `code`도 새로 붙이지 않는다. 내보내기의 404는 `code`가 없으면 인증 실패, 있으면 대상
없음이라는 뜻이다(`app/core/problems.py`).
"""

from __future__ import annotations

import json
from typing import Any

from kortravelcommon.ops.request_id import current_request_id

_MEDIA_TYPE = b"application/problem+json"


def field_errors(detail: Any) -> list[dict[str, str]]:
    """검증 오류 목록(`detail`)을 `{field, message}`로 줄인다. 검증 오류가 아니면 빈 목록이다."""
    if not isinstance(detail, list):
        return []
    return [{"field": ".".join(str(part) for part in item.get("loc") or ()), "message": str(item.get("msg", ""))}
            for item in detail if isinstance(item, dict)]


def _extend(body: bytes) -> bytes:
    try:
        content = json.loads(body)
    except ValueError:
        return body
    if not isinstance(content, dict):
        return body
    content.setdefault("request_id", current_request_id() or "-")
    content.setdefault("errors", field_errors(content.get("detail")))
    return json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode()


class ProblemFieldsMiddleware:
    """problem+json 응답의 본문만 모아 필드를 더한다. 다른 응답은 그대로 흘려보낸다."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start: dict | None = None
        chunks: list[bytes] = []

        async def extended(message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                headers = {name.lower(): value for name, value in message.get("headers", ())}
                if headers.get(b"content-type", b"").startswith(_MEDIA_TYPE) and b"content-encoding" not in headers:
                    start = message
                    return
            elif start is not None and message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if message.get("more_body"):
                    return
                body = _extend(b"".join(chunks))
                headers = [(name, value) for name, value in start["headers"] if name.lower() != b"content-length"]
                await send({**start, "headers": [*headers, (b"content-length", str(len(body)).encode())]})
                start = None
                message = {**message, "body": b"" if scope["method"] == "HEAD" else body}
            await send(message)

        await self.app(scope, receive, extended)
