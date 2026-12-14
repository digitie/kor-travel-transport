"""HTTP 집계의 관리자 권한·격리와 기존 응답 계약."""

import pytest
from fastapi import APIRouter
from starlette.testclient import TestClient

from app.core import ops_live
from app.core.config import Settings
from app.main import create_app

HEADERS = {"x-transport-admin-token": "test-secret-" * 4}
PATH = "/v1/ops/metrics"


def application(**kwargs):
    settings = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", seed_sample_data=False,
                        transport_admin_write_token=HEADERS["x-transport-admin-token"], **kwargs)
    return create_app(settings)


def test_metrics_opt_in_preserves_openapi(monkeypatch):
    monkeypatch.delenv("PROMETHEUS_METRICS_ENABLED", raising=False)
    default = application()
    assert TestClient(default).get(PATH, headers=HEADERS).status_code == 404
    monkeypatch.setenv("PROMETHEUS_METRICS_ENABLED", "true")
    enabled = application()
    assert TestClient(enabled).get(PATH, headers=HEADERS).status_code == 200
    assert enabled.openapi() == default.openapi()
    assert PATH not in enabled.openapi()["paths"]


@pytest.mark.parametrize("scopes", [{"ops:read"}, {"ops:metrics"}])
def test_metrics_require_admin_token_and_both_scopes(monkeypatch, scopes):
    client = TestClient(application(prometheus_metrics_enabled=True))
    assert client.get("/metrics").status_code == 404
    assert client.get(PATH).status_code == 404
    assert client.get(PATH, headers={"x-transport-admin-token": "bad"}).status_code == 404
    monkeypatch.setattr(ops_live, "ADMIN_SCOPES", frozenset(scopes))
    denied = client.get(PATH, headers=HEADERS)
    assert denied.status_code == 403
    assert "transport_http" not in denied.text


def test_app_local_samples_normalize_routes_and_preserve_response():
    app = application(prometheus_metrics_enabled=True)
    router = APIRouter()

    @router.get("/item/{item_id}")
    async def item(item_id: str):
        return {"id": item_id}

    @router.get("/error")
    async def error():
        raise ValueError("secret-error")

    app.include_router(router, prefix="/sample")
    client = TestClient(app, raise_server_exceptions=False)
    for value in ("secret-first", "secret-second"):
        response = client.get(f"/sample/item/{value}?key=secret-param")
        assert response.json() == {"id": value}
        assert "server-timing" in response.headers
    assert client.request("CUSTOM", "/secret-path").status_code == 404
    assert client.get("/sample/error").status_code == 500
    scrape = client.get(PATH, headers=HEADERS)
    assert scrape.status_code == 200
    assert scrape.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert scrape.headers["cache-control"] == "no-store"
    text = scrape.text
    labels = '{method="GET",route="/sample/item/{item_id}",status="200"}'
    assert f"transport_http_requests_total{labels} 2" in text
    assert f"transport_http_request_duration_seconds_count{labels} 2" in text
    assert f"transport_http_request_duration_seconds_sum{labels} " in text
    assert '{method="other",route="__unmatched__",status="404"} 1' in text
    assert '{method="GET",route="/sample/error",status="500"} 1' in text
    assert "secret" not in text and "CUSTOM" not in text
    assert client.get(PATH, headers=HEADERS).text == text
    other = TestClient(application(prometheus_metrics_enabled=True))
    assert "/sample" not in other.get(PATH, headers=HEADERS).text
