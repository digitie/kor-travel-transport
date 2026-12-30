"""업무 결과 시험용 로그인 BFF. 인증 경계 시험은 FastAPI의 원래 TestClient를 사용한다."""

import hashlib
import hmac

from fastapi.testclient import TestClient

from app.core.external_reads import READ_PROOF

TEST_ADMIN = "test-admin-read-79d24f-" * 2
TEST_FUEL = "test-fuel-read-52aa83-" * 2


def proof(token):
    return hmac.new(token.encode(), b"transport-admin-read-v1", hashlib.sha256).hexdigest()


def authenticate(request, settings):
    path = request.url.path
    if path == "/v1/transport/fuel/nearby" and request.method == "POST":
        request.headers.setdefault(READ_PROOF, settings.transport_fuel_map_token)
    elif ((request.method in {"GET", "HEAD"} and path.startswith("/v1/")
           and (path == "/v1/admin/collector-status" or not path.startswith(
               ("/v1/service/", "/v1/ops/", "/v1/internal/", "/v1/admin/", "/v1/transport/admin/")
           ))) or (request.method == "POST" and path == "/v1/fees/calculate")):
        token = settings.transport_admin_write_token
        if token:
            request.headers.setdefault(READ_PROOF, proof(token))


class ReadClient(TestClient):
    def __init__(self, app, **kwargs):
        super().__init__(app, **kwargs)
        self.event_hooks["request"].append(lambda request: authenticate(request, app.state.settings))
