"""fuel 공개 쌍의 좁은 경로·method·고정 upstream과 compose 분리를 검증한다."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
if not (ROOT / "docker-compose.fuel.yml").is_file():
    ROOT = Path("/app/compose-contract")
KIND_QUERY_CASES = [
    ("kinds=fuel_station", 422),
    ("kind=fuel_station", 200),
    ("kind=rail_station", 200),
    ("kind=fuel_station&kind=rail_station", 200),
    ("%6bind=rail_station", 200),
    ("kind=rail_station%26kind%3Dferry_port", 200),
    ("kinds=rail_station", 422),
    ("%6bind%73=rail_station", 422),
    ("kind=fuel_station&kinds=", 422),
    ("kinds=rail_station&kinds=fuel_station", 422),
    ("KiNd=rail_station", 200),
    ("kind=rail_station;kind=ferry_port", 200),
]


FUEL_TABLES = ("location ~ ^/v1/transport/fuel/(stations|statistics|price-distribution|area-catalog"
               "|region-boundary|stations/[1-9][0-9]*/price-history)$")
# backend로 넘기는 경로는 이것뿐이다. 값은 그 경로가 쓰는 사전 요청 판정 변수다.
PROXIED_LOCATIONS = {
    "location = /health": "$fuel_preflight",
    "location = /readyz": "$fuel_preflight",
    "location = /v1/transport/fuel/places": "$fuel_preflight",
    "location = /v1/transport/fuel/statistics/history": "$fuel_preflight",
    "location = /v1/transport/fuel/nearby": "$fuel_nearby_preflight",
    FUEL_TABLES: "$fuel_preflight",
}


def _proxied_locations(text):
    """`proxy_pass`가 있는 location의 머리와 본문. 블록 밖의 `proxy_pass`는 놓치지 않게 따로 센다."""
    blocks = re.findall(r"^    (location [^\n]*?) \{\n(.*?)^    \}$", text, flags=re.M | re.S)
    found = {head: body for head, body in blocks if "proxy_pass " in body}
    assert sum(body.count("proxy_pass ") for body in found.values()) == text.count("proxy_pass ")
    # 내부 확인 경로를 제외한 데이터 프록시 집합은 기존과 같아야 한다.
    auth = found.pop("location = /_map_check")
    assert "internal;" in auth and "auth_request off;" in auth
    assert "proxy_pass http://127.0.0.1:12302/map-auth/fuel/check;" in auth
    callback = found.pop("location = /auth/oauth/google/callback")
    android = found.pop("location ~ ^/map-auth/fuel-android/(start|exchange|native-start|session|logout)$")
    native = found.pop("location = /map-auth/fuel-android/native-exchange")
    assert "client_max_body_size 9k;" in native and "client_body_buffer_size 10k;" in native
    assert "client_max_body_size 2k;" in android
    assert "proxy_method POST;" in native
    for block in (native, android):
        for field in ("args", "http_origin", "http_cookie"):
            assert f'if (${field} != "")' in block
        assert "proxy_pass http://127.0.0.1:12302$uri;" in block
    car_callback = found.pop("location = /v1/my-car/callback")
    car = found.pop("location ~ ^/v1/my-car/fuel-android(/(connect|finish|refresh|cars/[0-9a-f-]+))?$")
    assert "Authorization" not in car_callback and "proxy_pass_request_body off;" in car_callback
    assert "proxy_pass http://127.0.0.1:12302/v1/my-car/callback;" in car_callback
    assert "client_max_body_size 2k;" in car and "proxy_method $request_method;" in car
    assert "proxy_pass http://127.0.0.1:12302$uri;" in car
    for field in ("args", "http_origin", "http_cookie"):
        assert f'if (${field} != "")' in car
    assert "~^[A-Z]+:/v1/my-car/fuel-android 0;" in text
    for block in (callback, android, native, car_callback, car):
        assert "auth_request off;" in block and "access_log off;" in block
        assert "limit_req zone=fuel_login " in block
        assert "X-Transport-" not in block and "$http_cookie;" not in block
    assert "proxy_pass http://127.0.0.1:12302/auth/oauth/google/callback;" in callback
    assert "Authorization" not in callback and "proxy_pass_request_body off;" in callback
    assert "~^POST:/map-auth/fuel-android/(start|exchange|native-start|native-exchange|logout)$ 1;" in text
    assert "~^GET:/map-auth/fuel-android/session$ 1;" in text
    assert "proxy_method $request_method;" in android
    assert "proxy_pass http://127.0.0.1:12302$uri;" in android
    assert "proxy_set_header Authorization $http_authorization;" in android
    return found


def test_fuel_compose_is_separate_two_role_reader_with_only_its_map_proof():
    config = yaml.safe_load((ROOT / "docker-compose.fuel.yml").read_text())
    assert config["name"] == "kor-travel-transport-fuel"
    services = config["services"]
    assert set(services) == {"fuel-api-gateway", "fuel-web"}
    assert all(service["network_mode"] == "host" for service in services.values())
    assert all("env_file" not in service and "volumes" not in service for service in services.values())
    gateway, web = services["fuel-api-gateway"], services["fuel-web"]
    assert set(gateway["environment"]) == {"TRANSPORT_FUEL_API_PORT", "TRANSPORT_FUEL_MAP_TOKEN"}
    assert gateway["environment"]["TRANSPORT_FUEL_MAP_TOKEN"] == "${TRANSPORT_FUEL_MAP_TOKEN:-}"
    assert "TRANSPORT_FUEL_MAP_TOKEN" not in web["environment"]
    assert gateway["environment"]["TRANSPORT_FUEL_API_PORT"].endswith(":-12307}")
    assert web["environment"]["TRANSPORT_UI_MODE"] == "fuel"
    assert web["environment"]["BACKEND_INTERNAL_URL"].startswith("http://127.0.0.1:")
    assert web["environment"]["BACKEND_INTERNAL_URL"].endswith(":-12307}")
    assert web["environment"]["TRANSPORT_FUEL_WEB_PORT"].endswith(":-12308}")
    assert not any(
        name in service["environment"]
        for service in services.values()
        for name in ["DATABASE_URL", "DAGSTER_HOME", "TRANSPORT_UI_PASSWORD", "TRANSPORT_UI_SESSION_SECRET"]
    )
    assert gateway["build"]["dockerfile"] == "deploy/transport-fuel/Dockerfile.gateway"
    assert web["build"]["dockerfile"] == "packages/kor-travel-transport-admin/frontend/Dockerfile"


def test_gateway_uses_fixed_fuel_alias_and_rejects_other_readers_and_credentials():
    text = (ROOT / "deploy/transport-fuel/api-gateway.conf.template").read_text()
    assert "location = /v1/transport/fuel/places" in text
    # kind와 판정한 limit을 마지막에 붙여 Starlette의 마지막 값 규칙으로 고정한다.
    assert ("$fuel_reader/v1/transport/features/places?$args&kind=fuel_station"
            "&limit=$fuel_places_limit;") in text
    assert "proxy_method GET;" in text
    assert "proxy_set_header Host 127.0.0.1;" in text
    assert 'proxy_set_header Authorization "";' in text
    assert 'proxy_set_header Cookie "";' in text
    assert 'proxy_set_header X-Forwarded-For "";' in text
    assert "proxy_hide_header Set-Cookie;" in text
    assert "location / { return 404; }" in text
    assert "if ($fuel_read_method = 0) { return 405; }" in text
    assert set(_proxied_locations(text)) == set(PROXIED_LOCATIONS)
    assert "stations/[1-9][0-9]*/price-history" in text
    assert "|price-distribution|" in text
    assert "|statistics|price-distribution|" in text
    # 장기 추이는 동시 상한이 있는 정확 일치 location이다(정규식에서 뺐다).
    assert "location = /v1/transport/fuel/statistics/history {" in text
    assert not any("statistics/history" in head for head in _proxied_locations(text) if head.startswith("location ~"))
    assert not any("nearby" in head for head in _proxied_locations(text) if head.startswith("location ~"))
    assert "|area-catalog|" in text
    assert "regions" not in text and "/mcp" not in text and "/exports/" not in text
    assert "$arg_zoom" not in text and "zoom=" not in text


def test_public_cors_is_exact_and_preflight_never_reaches_upstream():
    text = (ROOT / "deploy/transport-fuel/api-gateway.conf.template").read_text()
    assert '"https://fuel.digitie.mywire.org" "https://fuel.digitie.mywire.org";' in text
    assert '"OPTIONS:https://fuel.digitie.mywire.org:GET" 1;' in text
    assert '"OPTIONS:https://fuel.digitie.mywire.org:HEAD" 1;' in text
    assert "~^OPTIONS: 2;" in text
    for head, body in _proxied_locations(text).items():
        variable = PROXIED_LOCATIONS[head]
        refused = body.index(f"if ({variable} = 2) {{ return 403; }}")
        allowed = body.index(f"if ({variable} = 1) {{ return 204; }}")
        assert refused < allowed < body.index("proxy_pass "), head
    assert "add_header Access-Control-Allow-Credentials" not in text
    assert 'add_header Access-Control-Allow-Origin "*"' not in text
    # 장소 지도 429·504의 Retry-After를 다른 출처 화면도 읽어 재조회 시각을 정한다.
    # X-Limit-Applied(places 200에 backend가 붙이는 적용 limit)도 다른 출처 화면이 읽는다.
    assert 'add_header Access-Control-Expose-Headers "ETag, Retry-After, X-Limit-Applied" always;' in text
    assert "proxy_hide_header Access-Control-Expose-Headers;" in text


def test_fuel_gateway_image_has_no_python_or_migration_role():
    text = (ROOT / "deploy/transport-fuel/Dockerfile.gateway").read_text()
    # common 권장안 nginx 안정 줄 + multi-arch index digest. scripts/gateway-probe.py NGINX_IMAGE와 같은 값이다.
    froms = [line for line in text.splitlines() if line.startswith("FROM ")]
    assert froms == ["FROM nginx:1.30-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"]
    assert "org.opencontainers.image.revision=$RELEASE_SHA" in text
    assert "COPY --chmod=0644 deploy/transport-fuel/api-gateway.conf.template" in text
    assert "RUN " not in text and "uvicorn" not in text and "alembic" not in text


def test_nearby_gateway_accepts_only_the_bounded_body_reader():
    text = (ROOT / "deploy/transport-fuel/api-gateway.conf.template").read_text()
    assert '"POST:/v1/transport/fuel/nearby" 1;' in text
    block = text.split("location = /v1/transport/fuel/nearby {", 1)[1].split("\n    }", 1)[0]
    for directive in ('if ($request_method != POST) { return 405; }', 'if ($args != "") { return 400; }',
                      'client_max_body_size 1k;', 'proxy_method POST;', 'limit_conn fuel_nearby 2;',
                      'limit_conn_status 429;', 'error_page 429 = @fuel_nearby_busy;',
                      'proxy_pass $fuel_reader/v1/transport/fuel/nearby;'):
        assert directive in block
    assert "limit_conn_zone $server_port zone=fuel_nearby:1m;" in text


def test_only_verified_sessions_reach_fuel_and_ev_readers():
    for app in ("ev", "fuel"):
        root = ROOT / "deploy" / f"transport-{app}"
        text = (root / "api-gateway.conf.template").read_text()
        assert "resolver " not in text
        server = text.split("server {", 1)[1].split("    location", 1)[0]
        assert "auth_request /_map_check;" in server
        assert f"auth_request_set ${app}_check_status $upstream_status;" in server
        assert "proxy_pass_request_headers off;" in server
        assert 'add_header Cache-Control "private, no-store" always;' in server
        token = "TRANSPORT_" + app.upper() + "_MAP_TOKEN"
        assert f'map ${app}_check_status ${app}_map_proof {{\n    default "";\n    204 "${{{token}}}";\n}}' in text
        assert f'map ${app}_map_proof ${app}_reader {{\n    "" "";\n    default http://127.0.0.1:12302;\n}}' in text
        assert f"proxy_set_header X-Transport-Map-Client {app};" in server
        assert f"proxy_set_header X-Transport-Read-Proof ${app}_map_proof;" in server
        assert text.count("auth_request off;") == (8 if app == "fuel" else 4)
        for path in ("health", "readyz"):
            block = text.split(f"    location = /{path} {{", 1)[1].split("\n    }", 1)[0]
            assert "auth_request off;" in block
            assert f"proxy_pass http://127.0.0.1:12302/{path};" in block
        block = text.split("    location = /_map_check {", 1)[1].split("\n    }", 1)[0]
        assert "auth_request off;" in block
        assert "internal;" in block and "proxy_pass_request_body off;" in block
        assert "proxy_method GET;" in block and "proxy_pass_request_headers off;" in block
        assert "proxy_set_header Host 127.0.0.1;" in block
        assert f"proxy_pass http://127.0.0.1:12302/map-auth/{app}/check;" in block
        assert "proxy_pass https:" not in text
        assert ("proxy_set_header Authorization $http_authorization;" in block) == (app == "fuel")
        assert text.count("proxy_set_header Cookie $http_cookie;") == 1


def test_google_callbacks_use_only_their_fixed_service_header():
    for app in ("fuel", "ev", "parking"):
        config = ("transport-admin/parking-callback.conf" if app == "parking"
                  else f"transport-{app}/api-gateway.conf.template")
        text = (ROOT / "deploy" / config).read_text()
        callback = text.split("    location = /auth/oauth/google/callback {", 1)[1].split("\n    }", 1)[0]
        assert "proxy_pass_request_headers off;" in text.split("    location", 1)[0]
        assert "proxy_pass_request_body off;" in callback
        assert "if ($request_method != GET) { return 405; }" in callback
        assert f"proxy_set_header X-KT-Login-Callback {app};" in callback
        assert text.count("X-KT-Login-Callback") == 1
        assert "proxy_pass http://127.0.0.1:12302/auth/oauth/google/callback;" in callback
        if app == "parking":
            assert "location / { return 404; }" in text and text.count("proxy_pass ") == 1
            assert "access_log off;" in text
        else:
            assert "access_log off;" in callback and "auth_request off;" in callback
