"""공용 OpenAPI 규약과의 대조: 오류 본문, 운영 경로, 인증 선언."""

import asyncio

import pytest
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.problem_fields import field_errors
from app.main import create_app

PROBLEM = "application/problem+json"


def test_validation_error_names_the_field(client):
    response = client.get("/v1/transport/ev/map", params={"zoom": "x"})
    body = response.json()
    assert response.status_code == 422 and response.headers["content-type"] == PROBLEM
    assert int(response.headers["content-length"]) == len(response.content)
    assert body["request_id"] == response.headers["x-request-id"]
    assert [error["field"] for error in body["errors"]] == [
        "query.min_longitude", "query.min_latitude", "query.max_longitude", "query.max_latitude", "query.zoom"]
    assert all(error["message"] for error in body["errors"])
    # 있던 필드는 그대로다.
    assert body["detail"][0]["loc"] == ["query", "min_longitude"] and body["instance"] == "/v1/transport/ev/map"


def test_every_kind_of_error_carries_the_request_id(client):
    hidden = client.get("/v1/admin/settings")
    missing = client.get("/v1/none")
    for response in (hidden, missing, client.get("/v1/service/exports/airports")):
        body = response.json()
        assert response.status_code == 404 and body["errors"] == []
        assert body["request_id"] == response.headers["x-request-id"] != "-"
        # 인증 실패와 "대상 없음"은 `code`가 있는지로 가른다. 없던 `code`를 만들지 않는다.
        assert "code" not in body
    assert hidden.json()["request_id"] != missing.json()["request_id"]
    wrong_method = client.delete("/health")
    assert wrong_method.status_code == 405 and wrong_method.json()["errors"] == []


def test_only_problem_bodies_are_touched(client):
    app = client.app

    async def chunks():
        yield b'{"type":"about:'
        yield b'blank","request_id":"mine"}'

    routes = {"/__plain": lambda: JSONResponse({"a": 1}, status_code=404),
              "/__chunks": lambda: StreamingResponse(chunks(), status_code=503, media_type=PROBLEM),
              "/__text": lambda: StreamingResponse(iter([b"not json"]), status_code=503, media_type=PROBLEM)}
    for path, handler in routes.items():
        app.add_api_route(path, handler, methods=["GET"])
    # 마지막 fallback mount보다 앞에 둔다.
    added = app.router.routes[-len(routes):]
    app.router.routes[:] = [*added, *app.router.routes[:-len(routes)]]
    assert client.get("/__plain").json() == {"a": 1}
    assert client.get("/__chunks").json() == {"type": "about:blank", "request_id": "mine", "errors": []}
    assert client.get("/__text").content == b"not json"


def test_field_errors_of_other_details():
    assert field_errors("문장") == field_errors({"a": 1}) == []
    assert field_errors([{"loc": ["body", "items", 0, "lat"], "msg": "m"}, "x"]) == [
        {"field": "body.items.0.lat", "message": "m"}]


def test_readyz_follows_the_database(client, monkeypatch):
    assert client.get("/readyz").json() == {"status": "ok", "ready": True}

    async def down(*_args, **_kwargs):
        raise OSError("private-host")

    monkeypatch.setattr(AsyncSession, "scalar", down)
    response = client.get("/readyz")
    assert response.status_code == 503 and response.headers["content-type"] == PROBLEM
    assert "private-host" not in response.text
    # 버전은 DB와 상관없다.
    assert client.get("/version").json() == {
        "service": "kor-travel-transport", "version": client.app.version,
        "commit": client.app.state.settings.release_sha}


def test_declared_security_matches_what_is_enforced(test_settings):
    """토큰이 필요하다고 적은 경로는 토큰 없이 404이고, 적지 않은 경로는 토큰을 이유로 막지 않는다."""
    app = create_app(test_settings)
    schema = app.openapi()
    assert set(schema["components"]["securitySchemes"]) == {"TransportServiceToken", "TransportAdminToken"}
    assert not {"HTTPValidationError", "ValidationError"} & set(schema["components"]["schemas"])
    with TestClient(app, raise_server_exceptions=False) as client:
        for path, methods in schema["paths"].items():
            for method, operation in methods.items():
                guarded = "security" in operation
                assert guarded == (path.startswith(("/v1/service/", "/v1/admin/", "/v1/transport/admin/", "/v1/ops/"))
                                   and path != "/v1/admin/collector-status"), path
                if guarded:
                    assert client.request(method, path.replace("{", "").replace("}", "")).status_code == 404, path


@pytest.mark.parametrize("path,codes", [
    ("/v1/transport/rail/general/stations", {"429", "502", "503"}), ("/v1/transport/rail/general/guide", {"429", "502"}),
    ("/v1/transport/highways/road-traffic", {"429", "502", "504"}), ("/v1/transport/statistics", {"429", "504"}),
    ("/v1/service/transport/status", {"404", "409", "503"}), ("/readyz", {"503"}),
])
def test_errors_are_declared(test_settings, path, codes):
    responses = create_app(test_settings).openapi()["paths"][path]["get"]["responses"]
    assert codes <= set(responses)
    for code in codes:
        assert responses[code]["content"] == {PROBLEM: {"schema": {"$ref": "#/components/schemas/ProblemDetails"}}}


def test_problem_schema_requires_what_every_backend_error_carries(test_settings, client):
    required = create_app(test_settings).openapi()["components"]["schemas"]["ProblemDetails"]["required"]
    assert {"request_id", "errors"} <= set(required) and "code" not in required
    assert set(required) <= set(client.get("/v1/none").json())


def test_other_origins_can_read_the_response_headers(client):
    origin = client.app.state.settings.cors_origins[0]
    response = client.get("/version", headers={"Origin": origin})
    assert response.headers["access-control-expose-headers"] == "ETag, Retry-After, X-Request-ID"


def test_busy_statistics_say_when_to_retry(client):
    client.app.state.transport_statistics_miss_semaphore = asyncio.Semaphore(0)
    response = client.get("/v1/transport/statistics")
    assert response.status_code == 429 and response.headers["retry-after"] == "2"
