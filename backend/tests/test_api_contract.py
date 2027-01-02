"""공용 OpenAPI 규약과의 대조: 오류 본문, 운영 경로, 인증 선언."""

import asyncio
import json

import pytest
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.problem_fields import COMMON_CODES, ProblemFieldsMiddleware, field_errors
from app.main import create_app

PROBLEM = "application/problem+json"


def test_validation_error_names_the_field(client):
    response = client.get("/v1/transport/ev/map", params={"zoom": "x"})
    body = response.json()
    assert response.status_code == 422 and response.headers["content-type"] == PROBLEM
    assert int(response.headers["content-length"]) == len(response.content)
    assert body["request_id"] == response.headers["x-request-id"]
    assert body["code"] == "VALIDATION_ERROR"
    assert [error["field"] for error in body["errors"]] == ["query.zoom"]
    assert all(error["message"] for error in body["errors"])
    # 있던 필드는 그대로다.
    assert body["detail"][0]["loc"] == ["query", "zoom"] and body["instance"] == "/v1/transport/ev/map"


def test_every_kind_of_error_carries_the_request_id(client):
    hidden = client.get("/v1/admin/settings")
    missing = client.get("/v1/none")
    for response in (hidden, missing, client.get("/v1/service/exports/airports")):
        body = response.json()
        assert response.status_code == 404 and body["errors"] == []
        assert body["request_id"] == response.headers["x-request-id"] != "-"
        assert body["code"] == "ROUTE_NOT_FOUND"
    assert hidden.json()["request_id"] != missing.json()["request_id"]
    wrong_method = client.delete("/health")
    assert wrong_method.status_code == 405 and wrong_method.json()["errors"] == []
    assert wrong_method.json()["code"] == "METHOD_NOT_ALLOWED"


@pytest.mark.parametrize("prefix", ["/v1/admin", "/v1/transport/admin", "/v1/ops"])
def test_a_missing_route_and_a_refused_token_look_the_same(client, prefix):
    real = {"/v1/admin": "/settings", "/v1/transport/admin": "/rail-station-mappings", "/v1/ops": "/capabilities"}
    bodies = [client.get(prefix + path).json() for path in (real[prefix], "/none")]
    for body in bodies:
        del body["instance"], body["request_id"]
    assert bodies[0] == bodies[1] and bodies[0]["code"] == "ROUTE_NOT_FOUND"


@pytest.mark.parametrize("status,code", [*COMMON_CODES.items(), (400, "HTTP_ERROR"), (413, "HTTP_ERROR")])
def test_common_codes_fill_only_what_is_missing(status, code):
    async def body(given):
        sent = []

        async def app(_scope, _receive, send):
            await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", PROBLEM.encode())]})
            await send({"type": "http.response.body", "body": json.dumps(given).encode()})

        async def send(message):
            sent.append(message)

        await ProblemFieldsMiddleware(app)({"type": "http", "method": "GET"}, None, send)
        return json.loads(sent[1]["body"])["code"]

    assert asyncio.run(body({})) == asyncio.run(body({"code": None})) == code
    assert asyncio.run(body({"code": "STATION_NOT_FOUND"})) == "STATION_NOT_FOUND"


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
    assert client.get("/__chunks").json() == {
        "type": "about:blank", "request_id": "mine", "code": "SERVICE_UNAVAILABLE", "errors": []}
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
    """서비스와 관리 경로를 숨기고 나머지 데이터는 지정한 읽기 인증 없이는 열지 않는다."""
    from app.core.external_reads import POLICY
    app = create_app(test_settings)
    schema = app.openapi()
    assert set(schema["components"]["securitySchemes"]) == {
        "TransportServiceToken", "TransportAdminToken", "TransportExternalKey", "TransportBrowserKey", "TransportReadProof",
        "FuelSession", "EvSession", "FuelAndroidSession",
    }
    assert not {"HTTPValidationError", "ValidationError"} & set(schema["components"]["schemas"])
    with TestClient(app, raise_server_exceptions=False) as client:
        for path, methods in schema["paths"].items():
            for method, operation in methods.items():
                if not path.startswith("/v1/"):
                    assert not operation.get("security")
                    continue
                response = client.request(method, path.replace("{", "").replace("}", ""))
                if path.startswith("/v1/my-car/"):
                    # 공개 로그인 세션을 본다. 설정이 없으면 언제나 404다(tests/test_my_car.py).
                    assert bool(operation.get("security")) == (path != "/v1/my-car/callback")
                    assert response.status_code == 404, path
                    continue
                if path in POLICY.paths:
                    assert operation["security"] == [{"TransportExternalKey": []}, {"TransportBrowserKey": []}]
                    assert response.status_code == 401, path
                elif (path.startswith(("/v1/service/", "/v1/admin/", "/v1/transport/admin/", "/v1/ops/"))
                      and path != "/v1/admin/collector-status"):
                    assert operation["security"] and response.status_code == 404, path
                else:
                    assert operation["security"] == [{"TransportReadProof": []}]
                    assert response.status_code == 401, path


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
    assert {"code", "request_id", "errors"} <= set(required)
    assert set(required) <= set(client.get("/v1/none").json())


def test_other_origins_can_read_the_response_headers(client):
    origin = client.app.state.settings.cors_origins[0]
    response = client.get("/version", headers={"Origin": origin})
    assert response.headers["access-control-expose-headers"] == "ETag, Retry-After, X-Request-ID"


def test_busy_statistics_say_when_to_retry(client):
    client.app.state.transport_statistics_miss_semaphore = asyncio.Semaphore(0)
    response = client.get("/v1/transport/statistics")
    assert response.status_code == 429 and response.headers["retry-after"] == "2"


NEW = {"min_lon": "126", "min_lat": "37", "max_lon": "128", "max_lat": "38"}
OLD = {"min_longitude": "126", "min_latitude": "37", "max_longitude": "128", "max_latitude": "38"}


@pytest.mark.parametrize("path,extra", [
    ("/v1/transport/ev/stations", {}), ("/v1/transport/ev/map", {"zoom": "9"}),
    ("/v1/transport/features/places", {"kind": "airport", "zoom": "13"}),
])
def test_map_reads_take_either_set_of_names_but_not_both(client, path, extra):
    # 자료가 없으면 503일 수 있다. 여기서는 질의를 받아들였는지만 본다.
    new, old = (client.get(path, params={**extra, **box}) for box in (NEW, OLD))
    assert new.status_code == old.status_code != 422
    if new.status_code == 200:
        assert new.json().get("items") == old.json().get("items")
    for mixed in ({**NEW, **OLD}, {**NEW, "min_longitude": "126"}, {**NEW, "center_longitude": "127", "center_latitude": "37"},
                  {"min_lon": "126", "min_latitude": "37", "max_lon": "128", "max_latitude": "38"}):
        response = client.get(path, params={**extra, **mixed})
        assert response.status_code == 400 and response.json()["code"] == "HTTP_ERROR", mixed
    for wrong in ({"min_lon": "126"}, {"min_longitude": "126"},
                  {**NEW, "min_lon": "129"}, {**NEW, "max_lat": "91"}, {**NEW, "min_lat": "nan"}):
        assert client.get(path, params={**extra, **wrong}).status_code == 422, wrong


def test_map_center_takes_either_set_of_names(client):
    path, area = "/v1/transport/features/places", {"kind": "fuel_station", "zoom": "13"}
    new, old = {"center_lon": "127", "center_lat": "37.5"}, {"center_longitude": "127", "center_latitude": "37.5"}
    for query in ({**NEW, **new}, {**OLD, **old}):
        assert "fuel_center_sigungu" in client.get(path, params={**area, **query}).json()
    assert client.get(path, params={**area, **NEW, "center_lon": "127"}).status_code == 422
    for mixed in ({**NEW, **old}, {**NEW, **new, **old}, {**NEW, "center_lon": "127", "center_latitude": "37.5"}):
        assert client.get(path, params={**area, **mixed}).status_code == 400, mixed


def test_the_map_bounds_are_required_for_the_ev_map(client):
    assert client.get("/v1/transport/ev/map", params={"zoom": "9"}).status_code == 422


def test_readable_names_come_first_in_the_schema(test_settings):
    paths = create_app(test_settings).openapi()["paths"]
    for path in ("/v1/transport/ev/stations", "/v1/transport/ev/map", "/v1/transport/features/places"):
        assert "400" in paths[path]["get"]["responses"]
        found = {item["name"]: item.get("deprecated", False) for item in paths[path]["get"]["parameters"]}
        assert [found[name] for name in NEW] == [False] * 4 and [found[name] for name in OLD] == [True] * 4
