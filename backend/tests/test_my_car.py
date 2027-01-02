"""내 차 연결. 현대자동차는 가짜 응답이고, 로그인 저장소는 시험 DB의 같은 모양 표다."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from kortravelcommon.service_login.models import MapBase, MapGrant, MapUser
from pydantic import ValidationError
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.main import create_app
from app.models import MyCarConnection, MyCarGrant, MyCarVehicle
from app.services.hyundai import Hyundai, HyundaiError
from app.services.my_car import _digest

OWNER, STRANGER = UUID(int=1), UUID(int=2)
DOMAIN = "example.test"
WEB = {"fuel": f"https://fuel.{DOMAIN}", "ev": f"https://ev.{DOMAIN}"}
SECRET = "client-secret-value"


class FakeHyundai:
    """부른 주소를 모으고, 시험이 정한 값을 돌려준다."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.forms: list[dict[str, str]] = []
        self.issued = 0
        self.token_error: dict | None = None
        self.valid: set[str] = set()
        self.errors: dict[str, tuple[int, str]] = {}
        self.delay = 0.0
        self.cars = [
            {"carId": "RAW-GAS-1", "carNickname": "초록 차", "carType": "GN", "carSellname": "가솔린"},
            {"carId": "RAW-EV-2", "carNickname": "", "carType": "EV", "carSellname": "하늘 차"},
        ]
        self.body = {
            "dte": {"timestamp": "20270102081200", "value": 312, "unit": 1},
            "odometer": {"odometers": [
                {"timestamp": "20270101080000", "value": 100, "unit": 1},
                {"timestamp": "20270102081200", "value": 24180, "unit": 1}]},
            "battery": {"soc": 42, "timestamp": "20270102081200"},
            "charging": {"batteryPlugin": 0, "batteryCharge": False, "soc": 42, "timestamp": "20270102081200"},
        }
        self.lit: set[str] = set()

    def paths(self) -> list[str]:
        return [path for _, path in self.calls]

    async def respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if self.delay:
            await asyncio.sleep(self.delay)
        if path.endswith("/oauth2/token"):
            assert request.headers["authorization"].startswith("Basic ")
            form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
            self.forms.append(form)
            if self.token_error:
                return httpx.Response(400, json=self.token_error)
            if form["grant_type"] == "delete":
                return httpx.Response(200, json={"result": "success"})
            self.issued += 1
            token = f"ACCESS-{self.issued}"
            self.valid = {token}
            return httpx.Response(200, json={"access_token": token, "refresh_token": f"REFRESH-{self.issued}",
                                             "token_type": "Bearer", "expires_in": 3600})
        if request.headers.get("authorization", "").removeprefix("Bearer ") not in self.valid:
            return httpx.Response(401, json={"errCode": "4011", "errMsg": "expired"})
        last = path.rsplit("/", 1)[-1]
        if last in self.errors:
            status, code = self.errors[last]
            return httpx.Response(status, json={"errCode": code, "errMsg": "RAW-GAS-1"})
        if last == "carlist":
            return httpx.Response(200, json={"cars": self.cars})
        if "/warning/" in path:
            return httpx.Response(200, json={"status": last in self.lit})
        return httpx.Response(200, json=self.body[last])


@pytest.fixture
def provider() -> FakeHyundai:
    return FakeHyundai()


def _configured(settings: Settings) -> Settings:
    return settings.model_copy(update={
        "transport_my_car_client_id": "client-id", "transport_my_car_client_secret": _secret(SECRET),
        "transport_my_car_allowed_users": str(OWNER), "transport_credential_encryption_key": _secret(KEY)})


def _secret(value: str):
    from pydantic import SecretStr

    return SecretStr(value)


KEY = Fernet.generate_key().decode()


@pytest.fixture
def app(test_settings, monkeypatch, provider):
    for name, value in {"DOMAIN": DOMAIN, "GOOGLE_CLIENT_ID": "google", "GOOGLE_CLIENT_SECRET": "google-secret",
                        "PKCE_SECRET": "p" * 40, "DATABASE_URL": "postgresql+asyncpg://unused/unused"}.items():
        monkeypatch.setenv("TRANSPORT_MAP_AUTH_" + name, value)
    url = test_settings.database_url

    async def prepare() -> None:
        engine = create_async_engine(url, poolclass=NullPool)
        async with engine.begin() as db:
            await db.execute(text("DROP SCHEMA IF EXISTS map_auth CASCADE"))
            await db.execute(text("CREATE SCHEMA map_auth"))
            await db.run_sync(MapBase.metadata.create_all)
            for user in (OWNER, STRANGER):
                await db.execute(insert(MapUser).values(id=user, google_sub=str(user), verified_email="map@example.com"))
                for client in ("fuel", "ev", "fuel-android"):
                    await db.execute(insert(MapGrant).values(
                        digest=_digest(_token(user, client)), client=client, kind="session", remember=True,
                        expires_at=datetime.now(timezone.utc) + timedelta(hours=1), user_id=user))
        await engine.dispose()

    async def remove() -> None:
        engine = create_async_engine(url, poolclass=NullPool)
        async with engine.begin() as db:
            await db.execute(text("DROP SCHEMA map_auth CASCADE"))
        await engine.dispose()

    asyncio.run(prepare())
    application = create_app(_configured(test_settings))
    application.state.my_car._login_engine = create_async_engine(url, poolclass=NullPool)
    application.state.my_car.hyundai.transport = httpx.MockTransport(provider.respond)
    yield application
    asyncio.run(remove())


@pytest.fixture
def api(app):
    with TestClient(app) as client:
        yield client


def _token(user: UUID, client: str) -> str:
    return f"{client}-{user.int}".replace("-", "_").ljust(42, "x") + "A"


def _headers(client: str, user: UUID = OWNER) -> dict[str, str]:
    token = _token(user, client)
    if client == "fuel-android":
        return {"Authorization": f"Bearer {token}"}
    return {"Cookie": f"__Host-kt-{client}={token}", "Origin": WEB[client]}


def _connect(api: TestClient, client: str = "fuel") -> dict:
    started = api.post(f"/v1/my-car/{client}/connect", headers=_headers(client))
    assert started.status_code == 200, started.text
    state = parse_qs(urlsplit(started.json()["authorize_url"]).query)["state"][0]
    back = api.get("/v1/my-car/callback", params={"state": state, "code": "AUTH-CODE"}, follow_redirects=False)
    assert back.status_code == 303
    ticket = back.headers["location"].partition("car_code=")[2]
    done = api.post(f"/v1/my-car/{client}/finish", headers=_headers(client), json={"code": ticket})
    assert done.status_code == 200, done.text
    return done.json()


def _db(app, statement):
    async def run():
        engine = create_async_engine(app.state.settings.database_url, poolclass=NullPool)
        async with engine.begin() as db:
            result = await db.execute(statement)
            rows = result.all() if result.returns_rows else None
        await engine.dispose()
        return rows

    return asyncio.run(run())


def _age(app, **values) -> None:
    _db(app, update(MyCarConnection).values(**values))


ROUTES = [("GET", ""), ("POST", "/connect"), ("POST", "/finish"), ("POST", "/refresh"),
          ("PATCH", f"/cars/{UUID(int=9)}"), ("PATCH", "/cars/wrong"), ("DELETE", "")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_only_an_allowed_account_sees_anything(api, method, path):
    url = "/v1/my-car/fuel" + path
    unknown = api.request(method, "/v1/no-such-path", content=b"{")
    for headers in ({}, _headers("fuel", STRANGER), _headers("ev"), _headers("fuel-android"),
                    {**_headers("fuel"), "Origin": "https://evil.example"}, {"Cookie": "__Host-kt-fuel=short"}):
        response = api.request(method, url, headers=headers, content=b"{")
        assert response.status_code == 404
        assert response.json()["detail"] == unknown.json()["detail"]
    assert api.request(method, "/v1/my-car/parking" + path, headers=_headers("fuel")).status_code == 404


def test_writes_need_the_web_origin(api):
    headers = _headers("fuel")
    del headers["Origin"]
    assert api.get("/v1/my-car/fuel", headers=headers).status_code == 200
    assert api.post("/v1/my-car/fuel/connect", headers=headers).status_code == 404


@pytest.mark.parametrize("missing", ["transport_my_car_client_id", "transport_my_car_client_secret",
                                     "transport_my_car_allowed_users", "transport_credential_encryption_key"])
def test_blank_settings_turn_everything_off(test_settings, app, missing):
    blank = "" if missing == "transport_my_car_allowed_users" else None
    closed = create_app(_configured(test_settings).model_copy(update={missing: blank}))
    client = TestClient(closed)
    for client_name in ("fuel", "ev", "fuel-android"):
        assert client.get(f"/v1/my-car/{client_name}", headers=_headers(client_name)).status_code == 404
    assert client.get("/v1/my-car/callback?state=a&code=b").status_code == 404


@pytest.mark.parametrize("blank", ["", None], ids=["compose가 넘기는 빈 값", "설정 없음"])
@pytest.mark.parametrize("users", ["", str(OWNER)], ids=["허용 계정 없음", "허용 계정만 있음"])
def test_deploying_without_a_project_changes_nothing(api, app, test_settings, provider, blank, users):
    """현대자동차 프로젝트가 나오기 전에 배포한 상태. 시작과 종료까지 돌려 DB와 외부 호출이 그대로인지 본다."""
    _connect(api)
    tables = (MyCarConnection, MyCarVehicle, MyCarGrant)
    before = [_db(app, select(table.__table__)) for table in tables]
    provider.calls.clear()
    closed = create_app(test_settings.model_copy(update={
        "transport_my_car_client_id": blank, "transport_my_car_client_secret": blank if blank is None else _secret(blank),
        "transport_my_car_allowed_users": users, "transport_credential_encryption_key": _secret(KEY)}))
    with TestClient(closed) as client:
        assert client.get("/health").status_code == 200
        unknown = client.get("/v1/no-such-path")
        for name in ("fuel", "ev", "fuel-android"):
            for method, path in ROUTES:
                response = client.request(method, f"/v1/my-car/{name}{path}", headers=_headers(name), content=b"{}")
                assert (response.status_code, response.json()["detail"]) == (404, unknown.json()["detail"])
        assert client.get("/v1/my-car/callback?state=a&code=b", follow_redirects=False).status_code == 404
        service = closed.state.my_car
        assert service._login_engine is None and not service._tasks and not hasattr(service, "hyundai")
    assert provider.calls == []
    assert [_db(app, select(table.__table__)) for table in tables] == before


def test_login_settings_are_required(test_settings, monkeypatch):
    monkeypatch.delenv("TRANSPORT_MAP_AUTH_DATABASE_URL", raising=False)
    client = TestClient(create_app(_configured(test_settings)))
    assert client.get("/v1/my-car/fuel", headers=_headers("fuel")).status_code == 404


def test_wrong_allowed_users_do_not_leak_into_the_error():
    with pytest.raises(ValidationError) as error:
        Settings(transport_my_car_allowed_users="someone-private")
    assert "someone-private" not in str(error.value)


def test_connects_and_reads_each_value_with_its_time(api, app, provider):
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json() == {"state": "none", "notice": None, "cars": []}
    state = _connect(api)
    gas, electric = state["cars"]
    assert state["state"] == "connected" and state["notice"] is None
    assert (gas["name"], gas["kind"], gas["primary"], gas["range_km"], gas["odometer_km"], gas["warnings"]) == (
        "초록 차", "gasoline", True, 312, 24180, [])
    assert datetime.fromisoformat(gas["range_at"]) == datetime(2027, 1, 1, 23, 12, tzinfo=timezone.utc)
    assert gas["battery_percent"] is gas["plug"] is None
    assert (electric["name"], electric["battery_percent"], electric["plug"], electric["charging"]) == (
        "하늘 차", 42, "none", False)
    # 전기차에는 주유 경고등을 묻지 않는다.
    assert "/api/v1/car/status/warning/RAW-EV-2/lowFuel" not in provider.paths()
    assert provider.forms[0]["redirect_uri"] == f"https://fuel-api.{DOMAIN}/v1/my-car/callback"
    # Fuel과 EV는 같은 서비스라 연결을 함께 쓴다. 저장한 값은 10분 동안 다시 쓴다.
    before = len(provider.calls)
    assert api.get("/v1/my-car/ev", headers=_headers("ev")).json() == state
    assert api.get("/v1/my-car/fuel-android", headers=_headers("fuel-android")).json() == state
    assert len(provider.calls) == before


def test_secrets_and_car_ids_never_leave_in_plain_text(api, app, provider, caplog):
    caplog.set_level(logging.DEBUG)
    provider.errors["dte"] = (500, "5001")
    state = _connect(api)
    row = _db(app, select(MyCarConnection.access_token, MyCarConnection.refresh_token))[0]
    cars = _db(app, select(MyCarVehicle.provider_id))
    # 시험용 클라이언트가 스스로 부른 주소를 적은 줄은 뺀다.
    logs = "\n".join(line for line in caplog.text.splitlines() if "http://testserver" not in line)
    assert "my_car_read_failed" in logs
    for value in (json.dumps(state), *row, *(car[0] for car in cars), logs):
        for secret in ("ACCESS-", "REFRESH-", "RAW-", "AUTH-CODE", SECRET):
            assert secret not in value
    assert state["notice"] == "read_failed"


def test_calls_are_not_written_to_the_call_log(monkeypatch, provider):
    from app.core import ops_console

    records: list = []
    monkeypatch.setattr(ops_console, "active", lambda: True)
    monkeypatch.setattr(ops_console.call_sink, "submit", records.append)

    async def handle(_transport, request):
        return await provider.respond(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    ops_console.uninstall_http_call_log()
    ops_console.install_http_call_log()
    try:
        provider.valid = {"T"}
        assert asyncio.run(Hyundai("a", "b", "c").driving_range("T", "RAW-GAS-1")).value == 312
    finally:
        ops_console.uninstall_http_call_log()
    assert records == []


def test_state_and_ticket_work_once_and_only_for_the_same_user(api, app, provider):
    started = api.post("/v1/my-car/fuel/connect", headers=_headers("fuel")).json()["authorize_url"]
    assert started.startswith("https://prd.kr-ccapi.hyundai.com/api/v1/user/oauth2/authorize?")
    state = parse_qs(urlsplit(started).query)["state"][0]

    def back(**query):
        return api.get("/v1/my-car/callback", params=query, follow_redirects=False).headers["location"]

    location = back(state=state, code="AUTH-CODE")
    ticket = location.partition("#car_code=")[2]
    assert location.startswith(WEB["fuel"] + "/#") and len(ticket) == 43
    assert back(state=state, code="AUTH-CODE") == WEB["fuel"] + "/#car_error=expired"
    # 교환권은 시작한 앱과 사용자만 쓴다. 돌아온 주소만으로는 토큰을 받지 않는다.
    assert provider.calls == []
    wrong = api.post("/v1/my-car/ev/finish", headers=_headers("ev"), json={"code": ticket})
    assert wrong.status_code == 409 and provider.calls == []
    assert api.post("/v1/my-car/fuel/finish", headers=_headers("fuel"), json={"code": ticket}).status_code == 200
    assert api.post("/v1/my-car/fuel/finish", headers=_headers("fuel"), json={"code": ticket}).status_code == 409


def test_cancelled_login_returns_to_the_app(api):
    started = api.post("/v1/my-car/fuel-android/connect", headers=_headers("fuel-android")).json()["authorize_url"]
    state = parse_qs(urlsplit(started).query)["state"][0]
    back = api.get("/v1/my-car/callback", params={"state": state, "error": "denied"}, follow_redirects=False)
    assert back.headers["location"] == "digitie-fuel://car?car_error=denied"
    assert back.headers["cache-control"] == "private, no-store"


def test_expired_state_is_refused(api, app):
    started = api.post("/v1/my-car/ev/connect", headers=_headers("ev")).json()["authorize_url"]
    _db(app, update(MyCarGrant).values(expires_at=datetime.now(timezone.utc)))
    state = parse_qs(urlsplit(started).query)["state"][0]
    back = api.get("/v1/my-car/callback", params={"state": state, "code": "x"}, follow_redirects=False)
    assert back.headers["location"].endswith("car_error=expired")


def test_refresh_reads_again_but_not_twice_in_a_minute(api, app, provider):
    _connect(api)
    again = api.post("/v1/my-car/fuel/refresh", headers=_headers("fuel"))
    assert again.status_code == 429 and again.headers["retry-after"] == "60"
    _age(app, read_at=datetime.now(timezone.utc) - timedelta(minutes=2))
    provider.body["dte"]["value"], provider.lit = 48, {"lowFuel"}
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["cars"][0]["range_km"] == 312
    car = api.post("/v1/my-car/fuel/refresh", headers=_headers("fuel")).json()["cars"][0]
    assert (car["range_km"], car["warnings"]) == (48, ["low_fuel"])


def test_failed_read_keeps_the_last_value_but_missing_data_clears_it(api, app, provider):
    _connect(api)
    old = datetime.now(timezone.utc) - timedelta(minutes=11)
    _age(app, read_at=old)
    provider.errors = {"dte": (500, "5001"), "tirePressure": (500, "5001")}
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state["notice"] == "read_failed"
    assert state["cars"][0]["range_km"] == 312 and state["cars"][0]["range_at"]
    assert state["cars"][0]["warnings"] is None  # 하나라도 모르면 "없음"이 아니다.
    _age(app, read_at=old)
    provider.errors = {"dte": (404, "4045")}
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state["notice"] is None
    assert state["cars"][0]["range_km"] is state["cars"][0]["range_at"] is None
    _age(app, read_at=old)
    provider.errors = {"carlist": (403, "5005")}
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state["notice"] == "consent" and len(state["cars"]) == 2


def test_token_is_renewed_once_for_parallel_reads(app, provider):
    with TestClient(app) as api:
        _connect(api)
        _age(app, access_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        provider.delay, provider.forms = 0.05, []
        connection = _db(app, select(MyCarConnection.id))[0][0]

        async def both():
            return await asyncio.gather(*(app.state.my_car._access(connection) for _ in range(5)))

        assert set(api.portal.call(both)) == {"ACCESS-2"}
        assert [form["refresh_token"] for form in provider.forms] == ["REFRESH-1"]


def test_rejected_token_is_renewed_and_then_reported_as_expired(api, app, provider):
    _connect(api)
    old = datetime.now(timezone.utc) - timedelta(minutes=11)
    _age(app, read_at=old)
    provider.valid = set()  # 만료 시각 전인데 거절된다.
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["state"] == "connected"
    assert provider.issued == 2
    _age(app, read_at=old)
    provider.valid, provider.token_error = set(), {"errCode": "4010"}
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state["state"] == "expired" and state["cars"][0]["range_km"] == 312
    before = len(provider.calls)
    assert api.post("/v1/my-car/fuel/refresh", headers=_headers("fuel")).json()["state"] == "expired"
    assert len(provider.calls) == before
    # 다시 연결하면 차와 고른 값이 이어진다.
    car = state["cars"][0]["id"]
    api.patch(f"/v1/my-car/fuel/cars/{car}", headers=_headers("fuel"), json={"fuel": "D047"})
    provider.token_error = None
    again = _connect(api)
    assert again["state"] == "connected" and (again["cars"][0]["id"], again["cars"][0]["fuel"]) == (car, "D047")


def test_outage_while_renewing_does_not_end_the_connection(api, app, provider, monkeypatch):
    _connect(api)
    _age(app, read_at=None, access_expires_at=datetime.now(timezone.utc))

    async def down(_request):
        raise httpx.ConnectError("RAW-GAS-1")

    app.state.my_car.hyundai.transport = httpx.MockTransport(down)
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert (state["state"], state["notice"]) == ("connected", "read_failed")


def test_change_primary_and_fuel(api, app):
    gas, electric = _connect(api)["cars"]

    def change(car, body):
        return api.patch(f"/v1/my-car/fuel/cars/{car['id']}", headers=_headers("fuel"), json=body)

    assert change(gas, {"fuel": "B034"}).json()["cars"][0]["fuel"] == "B034"
    assert [car["primary"] for car in change(electric, {"primary": True}).json()["cars"]] == [False, True]
    assert change(gas, {"fuel": None}).json()["cars"][0]["fuel"] is None
    for car, body in ((electric, {"fuel": "B027"}), (gas, {"fuel": "C004"}), (gas, {}), (gas, {"primary": False}),
                      (gas, {"name": "x"})):
        assert change(car, body).status_code == 422
    assert change({"id": uuid4()}, {"primary": True}).status_code == 404


def test_sold_car_disappears(api, app, provider):
    _connect(api)
    provider.cars = provider.cars[1:]
    _age(app, read_at=None)
    cars = api.get("/v1/my-car/ev", headers=_headers("ev")).json()["cars"]
    assert [(car["name"], car["primary"]) for car in cars] == [("하늘 차", True)]


@pytest.mark.parametrize("error", [None, {"errCode": "5001"}])
def test_disconnect_deletes_everything_even_if_the_provider_fails(api, app, provider, error):
    _connect(api)
    provider.token_error = error
    assert api.delete("/v1/my-car/ev", headers=_headers("ev")).status_code == 204
    assert provider.forms[-1]["grant_type"] == "delete" and provider.forms[-1]["access_token"] == "ACCESS-1"
    for table in (MyCarConnection, MyCarVehicle, MyCarGrant):
        assert _db(app, select(func.count()).select_from(table))[0][0] == 0
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["state"] == "none"
    assert api.delete("/v1/my-car/ev", headers=_headers("ev")).status_code == 204


@pytest.mark.parametrize("gone", ["user", "allowed"])
def test_sweep_ends_connections_of_gone_users(api, app, provider, gone):
    _connect(api)
    service = app.state.my_car
    api.portal.call(service.sweep)
    assert _db(app, select(func.count()).select_from(MyCarConnection))[0][0] == 1
    if gone == "user":
        _db(app, text("DELETE FROM map_auth.users"))
    else:
        service.allowed = frozenset({STRANGER})
    api.portal.call(service.sweep)
    assert _db(app, select(func.count()).select_from(MyCarConnection))[0][0] == 0
    assert provider.forms[-1]["grant_type"] == "delete"


def test_lan_cannot_reach_it(test_settings, app):
    local_only = create_app(_configured(test_settings).model_copy(update={"transport_login_loopback_only": True}))
    remote = TestClient(local_only, client=("192.0.2.8", 5000))
    assert remote.get("/v1/my-car/callback?state=a").status_code == 404
    assert TestClient(local_only, client=("127.0.0.1", 5000)).get(
        "/v1/my-car/callback?state=a", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("unit,value,expected", [(0, 1_000_000, 305), (1, 312, 312), (2, 48_000, 48), (3, 100, 161),
                                                 (9, 1, None), (1, -1, None), (1, "없음", None)])
def test_distance_units(provider, unit, value, expected):
    api = Hyundai("a", "b", "c")
    api.transport, provider.valid = httpx.MockTransport(provider.respond), {"T"}
    provider.body["dte"] = {"value": value, "unit": unit, "timestamp": "wrong"}
    reading = asyncio.run(api.driving_range("T", "car/../id"))
    assert (reading.value, reading.at) == (expected, None)
    assert provider.paths() == ["/api/v1/car/status/car/../id/dte"]


def test_plug_in_hybrid_uses_the_total_range(provider):
    api = Hyundai("a", "b", "c")
    api.transport, provider.valid = httpx.MockTransport(provider.respond), {"T"}
    provider.body["dte"] |= {"value": 40, "phevTotalValue": 620, "phevTotalUnit": 1}
    assert asyncio.run(api.driving_range("T", "id")).value == 620


def test_provider_error_kinds(provider):
    api = Hyundai("a", "b", "c")
    api.transport, provider.valid = httpx.MockTransport(provider.respond), {"T"}
    for status, code, kind in ((401, "4011", "auth"), (403, "5005", "consent"), (404, "4045", "no_data"),
                               (200, "4046", "no_data"), (500, "9999", "unavailable"), (302, "", "unavailable")):
        provider.errors["dte"] = (status, code)
        with pytest.raises(HyundaiError) as error:
            asyncio.run(api.driving_range("T", "id"))
        assert error.value.kind == kind
