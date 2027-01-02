"""호스트 네트워크의 인증 경로는 같은 장비의 BFF와 게이트웨이만 호출한다."""

from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send


class LocalLoginPeer:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope["path"]
            if path.startswith(("/map-auth/", "/v1/my-car/")) or path == "/auth/oauth/google/callback":
                peer = scope.get("client")
                if not peer or peer[0] not in ("127.0.0.1", "::1"):
                    await Response(status_code=404, headers={"Cache-Control": "no-store"})(scope, receive, send)
                    return
        await self.app(scope, receive, send)
