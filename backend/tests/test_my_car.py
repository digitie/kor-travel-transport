"""내 차 연결. 현대자동차는 가짜 응답이고, 로그인 저장소는 시험 DB의 같은 모양 표다."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient
from kortravelcommon.secrets import SecretDecryptError
from kortravelcommon.service_login.models import MapBase, MapGrant, MapUser
from pydantic import ValidationError
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.db.session import create_sync_engine
from app.main import create_app
from app.models import MyCarConnection, MyCarGrant, MyCarVehicle
from app.services import my_car as my_car_service
from app.services import my_car_keys
from app.services.hyundai import KST, WARNINGS, Hyundai, HyundaiError
from app.services.my_car import Caller, _digest

OWNER, STRANGER = UUID(int=1), UUID(int=2)
DOMAIN = "example.test"
WEB = {"fuel": f"https://fuel.{DOMAIN}", "ev": f"https://ev.{DOMAIN}"}
SECRET = "client-secret-value"
NONE = {"state": "none", "notice": None, "listed": False, "reading": False, "cars": []}
FIRST = {"state": "connected", "notice": None, "listed": False, "reading": False, "cars": [], "previous_revoked": True}


class FakeHyundai:
    """부른 주소를 모으고, 시험이 정한 값을 돌려준다."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.forms: list[dict[str, str]] = []
        self.issued = 0
        self.token_error: dict | None = None
        self.valid: set[str] = set()
        self.rejected_revokes: dict[str, tuple[int, str]] = {}
        #: 해지가 잠시 안 되는 횟수.
        self.revoke_outages = 0
        #: Client ID나 Secret이 틀렸다.
        self.wrong_client = False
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
                {"timestamp": "20270101231200", "value": 24180, "unit": 1}]},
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
            if self.wrong_client:
                return httpx.Response(401, json={"errCode": "4010"})
            if form["grant_type"] == "delete" and self.revoke_outages:
                self.revoke_outages -= 1
                return httpx.Response(503, json={"errCode": "5031"})
            if form["grant_type"] == "delete" and form["access_token"] in self.rejected_revokes:
                status, code = self.rejected_revokes[form["access_token"]]
                return httpx.Response(status, json={"errCode": code})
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


@pytest.fixture(autouse=True)
def never_call_the_real_service(monkeypatch):
    """가짜 응답이 빠진 시험이 현대자동차를 실제로 부르지 못하게 이름 풀이부터 막는다."""
    resolve = socket.getaddrinfo

    def guard(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else str(host)
        if name.endswith("hyundai.com"):
            pytest.fail("시험이 현대자동차를 실제로 부르려고 했습니다.")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guard)


@pytest.fixture
def provider() -> FakeHyundai:
    return FakeHyundai()


def _configured(settings: Settings) -> Settings:
    return settings.model_copy(update={
        "transport_my_car_client_id": "client-id", "transport_my_car_client_secret": _secret(SECRET),
        "transport_my_car_allowed_users": str(OWNER), "transport_my_car_encryption_key": _secret(KEY)})


def _secret(value: str):
    from pydantic import SecretStr

    return SecretStr(value)


KEY = Fernet.generate_key().decode()


@pytest.fixture
def app(test_settings, monkeypatch, provider):
    for name, value in {"DOMAIN": DOMAIN, "GOOGLE_CLIENT_ID": "google", "GOOGLE_CLIENT_SECRET": "google-secret",
                        "PKCE_SECRET": "p" * 40, "DATABASE_URL": "postgresql+asyncpg://unused/unused"}.items():
        monkeypatch.setenv("TRANSPORT_MAP_AUTH_" + name, value)
    monkeypatch.setattr("app.services.my_car.REVOKE_WAITS", (0, 0, 0))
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


def _ticket(api: TestClient, client: str = "fuel") -> str:
    started = api.post(f"/v1/my-car/{client}/connect", headers=_headers(client))
    assert started.status_code == 200, started.text
    state = parse_qs(urlsplit(started.json()["authorize_url"]).query)["state"][0]
    back = api.get("/v1/my-car/callback", params={"state": state, "code": "AUTH-CODE"}, follow_redirects=False)
    assert back.status_code == 303
    return back.headers["location"].partition("car_code=")[2]


def _finish(api: TestClient, client: str = "fuel") -> dict:
    done = api.post(f"/v1/my-car/{client}/finish", headers=_headers(client), json={"code": _ticket(api, client)})
    assert done.status_code == 200, done.text
    return done.json()


def _connect(api: TestClient, client: str = "fuel") -> dict:
    state = _finish(api, client)
    assert state.pop("previous_revoked") is True
    return state


def _again(api: TestClient, app, client: str = "fuel") -> dict:
    """10분이 지나 새로 읽은 값."""
    _age(app, read_at=None)
    answer = api.get(f"/v1/my-car/{client}", headers=_headers(client))
    assert answer.status_code == 200, answer.text
    return answer.json()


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
                                     "transport_my_car_allowed_users", "transport_my_car_encryption_key"])
def test_blank_settings_turn_everything_off(test_settings, app, missing):
    blank = "" if missing == "transport_my_car_allowed_users" else None
    # provider 키가 있어도 내 차 키를 대신하지 않는다.
    closed = create_app(_configured(test_settings).model_copy(update={
        "transport_credential_encryption_key": _secret(KEY), missing: blank}))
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
        "transport_my_car_allowed_users": users, "transport_my_car_encryption_key": _secret(KEY)}))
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


@pytest.mark.parametrize("users", ["", str(OWNER)], ids=["꺼짐", "켜짐"])
def test_provider_events_are_refused_without_a_trace(api, app, test_settings, provider, caplog, users):
    """콘솔에 적는 알림 주소. 받는 기능을 만들 때까지 아무 일도 하지 않고 거절하며 본문을 남기지 않는다."""
    _connect(api)
    tables = (MyCarConnection, MyCarVehicle, MyCarGrant)
    before = [_db(app, select(table.__table__)) for table in tables]
    provider.calls.clear()
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    client = TestClient(create_app(_configured(test_settings).model_copy(update={"transport_my_car_allowed_users": users})))
    answer = client.post("/v1/my-car/events", json={"userId": "RAW-USER", "carId": "RAW-GAS-1"})
    assert answer.status_code in (404, 405)
    assert "RAW-" not in answer.text + caplog.text
    assert provider.calls == [] and [_db(app, select(table.__table__)) for table in tables] == before


def test_login_settings_are_required(test_settings, monkeypatch):
    monkeypatch.delenv("TRANSPORT_MAP_AUTH_DATABASE_URL", raising=False)
    client = TestClient(create_app(_configured(test_settings)))
    assert client.get("/v1/my-car/fuel", headers=_headers("fuel")).status_code == 404


def test_wrong_allowed_users_do_not_leak_into_the_error():
    with pytest.raises(ValidationError) as error:
        Settings(transport_my_car_allowed_users="someone-private")
    assert "someone-private" not in str(error.value)


def test_wrong_encryption_key_stops_startup_without_leaking():
    with pytest.raises(ValidationError) as error:
        Settings(transport_my_car_encryption_key=KEY + ",private-key")
    assert "TRANSPORT_MY_CAR_ENCRYPTION_KEY의 2번째 항목" in str(error.value)
    assert "private-key" not in str(error.value) and KEY not in str(error.value)


def test_connects_and_reads_each_value_with_its_time(api, app, provider):
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json() == NONE
    state = _connect(api)
    gas, electric = state["cars"]
    assert state["state"] == "connected" and state["notice"] is None
    assert (gas["name"], gas["kind"], gas["primary"], gas["range_km"], gas["odometer_km"], gas["warnings"]) == (
        "초록 차", "gasoline", True, 312, 24180, [])
    # 같은 전송인데 거리의 시각은 한국 시각, 누적 거리의 시각은 UTC로 온다.
    assert datetime.fromisoformat(gas["range_at"]) == datetime(2027, 1, 1, 23, 12, tzinfo=timezone.utc)
    assert gas["odometer_at"] == gas["range_at"]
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

    # 앞선 시험이 설치한 기록기를 먼저 걷어야 한다. 나중에 걷으면 가짜 응답이 원래 전송으로 되돌아간다.
    ops_console.uninstall_http_call_log()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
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


@pytest.mark.parametrize("client,home", [("fuel", WEB["fuel"] + "/#"), ("ev", WEB["ev"] + "/#"),
                                         ("fuel-android", "digitie-fuel://car?")])
def test_late_return_goes_back_to_the_app_that_started(api, app, provider, client, home):
    started = api.post(f"/v1/my-car/{client}/connect", headers=_headers(client)).json()["authorize_url"]
    _db(app, update(MyCarGrant).values(expires_at=datetime.now(timezone.utc)))
    # 그사이 다른 사용자가 연결을 시작하거나 정리가 돌아도 돌아갈 곳을 잊지 않는다.
    app.state.my_car.allowed = frozenset({OWNER, STRANGER})
    assert api.post("/v1/my-car/fuel/connect", headers=_headers("fuel", STRANGER)).status_code == 200
    api.portal.call(app.state.my_car.sweep)
    state = parse_qs(urlsplit(started).query)["state"][0]

    def back():
        return api.get("/v1/my-car/callback", params={"state": state, "code": "x"}, follow_redirects=False).headers["location"]

    assert back() == home + "car_error=expired"
    assert _db(app, select(MyCarGrant.user_id)) == [(STRANGER,)]
    # 행이 없으면 어디서 시작했는지 알 수 없어 Fuel로 간다.
    assert back() == WEB["fuel"] + "/#car_error=expired"
    assert provider.calls == []
    _db(app, update(MyCarGrant).values(expires_at=datetime.now(timezone.utc) - timedelta(days=1)))
    api.portal.call(app.state.my_car.sweep)
    assert _db(app, select(func.count()).select_from(MyCarGrant))[0][0] == 0


def test_failed_first_read_is_not_an_empty_garage(api, app, provider):
    provider.errors = {"carlist": (500, "5001")}
    state = _connect(api)
    first = {"state": "connected", "notice": "read_failed", "listed": False, "reading": False, "cars": []}
    assert state == first
    # 지원하지 않는 차나 서비스 해지 같은 답은 차가 없다는 뜻이 아니다. 차가 없다는 답과 자료가 없다는 답만 빈 목록이다.
    for status, code in ((400, "4006"), (404, "4041"), (503, "5032")):
        provider.errors = {"carlist": (status, code)}
        assert _again(api, app) == first
    for code in ("4045", "4046"):
        provider.errors = {"carlist": (404, code)}
        assert _again(api, app) == first | {"notice": None, "listed": True}
        _age(app, listed=False)
    provider.errors, provider.cars = {}, []
    assert _again(api, app) == first | {"notice": None, "listed": True}


def test_missing_list_data_keeps_the_cars_and_choices(api, app, provider):
    gas, electric = _connect(api)["cars"]
    api.patch(f"/v1/my-car/fuel/cars/{gas['id']}", headers=_headers("fuel"), json={"fuel": "D047"})
    api.patch(f"/v1/my-car/fuel/cars/{electric['id']}", headers=_headers("fuel"), json={"primary": True})
    choices = [(gas["id"], "D047", False), (electric["id"], None, True)]
    provider.errors = {"carlist": (404, "4045")}
    state = _again(api, app)
    assert (state["notice"], state["listed"]) == (None, True)
    assert [(car["id"], car["fuel"], car["primary"]) for car in state["cars"]] == choices
    assert [(car["range_km"], car["battery_percent"], car["warnings"], car["failed"]) for car in state["cars"]] == [
        (None, None, None, [])] * 2
    # 다시 연결한 뒤라면 앞 연결의 차를 새 연결의 것처럼 보이지 않는다.
    hidden = _connect(api)
    assert (hidden["notice"], hidden["listed"], hidden["cars"]) == ("read_failed", False, [])
    provider.errors = {}
    assert [(car["id"], car["fuel"], car["primary"]) for car in _again(api, app)["cars"]] == choices


@pytest.mark.parametrize("path,car,name", [("dte", 0, "range"), ("battery", 1, "battery"), ("charging", 1, "charge")])
def test_each_car_tells_which_value_could_not_be_read(api, app, provider, path, car, name):
    """첫 읽기에서 못 읽은 값은 값이 없는 것과 나눠 알린다."""
    answer = provider.respond

    async def one_car(request):
        response = await answer(request)
        wanted = request.url.path.endswith(provider.cars[car]["carId"] + {"dte": "/dte"}.get(path, f"/ev/{path}"))
        return httpx.Response(503, json={"errCode": "5001"}) if wanted else response

    app.state.my_car.hyundai.transport = httpx.MockTransport(one_car)
    state = _connect(api)
    assert state["notice"] == "read_failed"
    assert [item["failed"] for item in state["cars"]] == [[name] if index == car else [] for index in range(2)]
    column = {"range": "range_km", "battery": "battery_percent", "charge": "plug"}[name]
    assert state["cars"][car][column] is None and state["cars"][1 - car]["range_km"] == 312
    # 다음에 읽히면 표시가 사라지고, 목록부터 안 되면 모든 차에 남는다.
    app.state.my_car.hyundai.transport = httpx.MockTransport(provider.respond)
    state = _again(api, app)
    assert state["notice"] is None and [item["failed"] for item in state["cars"]] == [[], []]
    provider.errors = {"carlist": (503, "5001")}
    state = _again(api, app)
    assert [item["failed"] for item in state["cars"]] == [["range"], ["range", "battery", "charge"]]
    assert [item["range_km"] for item in state["cars"]] == [312, 312]


def test_slow_first_read_finishes_behind_the_answer(api, app, provider, monkeypatch):
    monkeypatch.setattr("app.services.my_car.WAIT_SECONDS", 0.05)
    provider.delay = 0.2
    assert _finish(api) == FIRST | {"reading": True}
    service = app.state.my_car
    assert api.post("/v1/my-car/fuel/refresh", headers=_headers("fuel")).status_code == 429

    async def finished():
        await asyncio.wait(service._tasks)

    api.portal.call(finished)
    before = len(provider.calls)
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state["listed"] and not state["reading"] and [car["range_km"] for car in state["cars"]] == [312, 312]
    assert len(provider.calls) == before
    # 저장한 값이 있을 때도 읽는 중임을 알리고, 다 읽으면 새 값을 준다.
    provider.body["dte"]["value"] = 48
    _age(app, read_at=datetime.now(timezone.utc) - timedelta(minutes=2))
    state = api.post("/v1/my-car/fuel/refresh", headers=_headers("fuel")).json()
    assert (state["reading"], state["notice"], state["cars"][0]["range_km"]) == (True, None, 312)
    assert api.get("/v1/my-car/ev", headers=_headers("ev")).json()["reading"] is True
    api.portal.call(finished)
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert (state["reading"], state["cars"][0]["range_km"]) == (False, 48)
    # 읽다가 서버가 죽었으면 끝없이 읽는 중이라고 하지 않는다.
    _age(app, read_at=datetime.now(timezone.utc) - timedelta(minutes=3), finished_at=None)
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["reading"] is False


def test_disconnecting_while_reading_leaves_nothing(api, app, provider):
    _connect(api)
    _age(app, read_at=None)
    service, provider.delay = app.state.my_car, 0.1
    connection = _db(app, select(MyCarConnection.id))[0][0]

    async def both():
        reading = asyncio.create_task(service._load(connection))
        await asyncio.sleep(0.05)
        await service.disconnect(OWNER)
        await reading

    api.portal.call(both)
    assert provider.forms[-1]["grant_type"] == "delete"
    for table in (MyCarConnection, MyCarVehicle, MyCarGrant):
        assert _db(app, select(func.count()).select_from(table))[0][0] == 0
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json() == NONE


def test_unanswered_warning_keeps_its_last_state(api, app, provider):
    def lights():
        _age(app, read_at=None)
        car = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["cars"][0]
        return car["warnings"], car["warnings_unknown"]

    provider.lit = {"lowFuel", "washerFluid"}
    _connect(api)
    assert lights() == (["low_fuel", "washer_fluid"], False)
    # 주유 경고등만 답이 없다. 워셔액은 꺼졌다고 답했다.
    provider.lit, provider.errors = set(), {"lowFuel": (500, "5001")}
    assert lights() == (["low_fuel"], True)
    provider.errors = {name: (500, "5001") for name in WARNINGS.values()}
    assert lights() == (["low_fuel"], True)
    provider.errors = {}
    assert lights() == ([], False)
    provider.errors = {"tirePressure": (500, "5001")}
    assert lights() == ([], True)
    provider.errors = {name: (500, "5001") for name in WARNINGS.values()}
    assert lights() == (None, True)


def test_refresh_reads_again_but_not_twice_in_a_minute(api, app, provider):
    _connect(api)
    again = api.post("/v1/my-car/fuel/refresh", headers=_headers("fuel"))
    assert again.status_code == 429 and again.headers["retry-after"] == "60"
    _age(app, read_at=datetime.now(timezone.utc) - timedelta(minutes=2))
    provider.body["dte"]["value"], provider.lit = 48, {"lowFuel"}
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["cars"][0]["range_km"] == 312
    car = api.post("/v1/my-car/fuel/refresh", headers=_headers("fuel")).json()["cars"][0]
    assert (car["range_km"], car["warnings"]) == (48, ["low_fuel"])


@pytest.mark.parametrize("only", [None, "odometer", "tirePressure"])
def test_unregistered_car_is_told_apart_from_an_outage(api, app, provider, caplog, only):
    """개발자 콘솔에 등록하지 않은 차는 목록에는 있고 값만 모두 거절된다."""
    answer = provider.respond
    _connect(api)
    provider.errors = {"battery": (503, "5001")}

    async def refuse_gas(request):
        path = request.url.path
        wanted = "RAW-GAS-1" in path and (only is None or path.endswith(only))
        # 오류 번호 자리에 차 식별자가 와도 기록하지 않는다.
        return httpx.Response(405, json={"errCode": "4051", "errMsg": "RAW-GAS-1"}) if wanted else (
            httpx.Response(500, json={"errCode": "RAW-EV-2"}) if path.endswith("/ev/charging") else await answer(request))

    app.state.my_car.hyundai.transport = httpx.MockTransport(refuse_gas)
    caplog.clear()
    state = _again(api, app)
    gas, electric = state["cars"]
    assert state["notice"] == "read_failed"
    assert gas["failed"] == (["range", "unregistered"] if only is None else ["unregistered"])
    assert electric["failed"] == ["battery", "charge"]
    assert gas["range_km"] == 312  # 앞서 읽은 값은 둔다.
    assert "my_car_read_failed kind=unavailable,unregistered code=4051,5001,http500" in caplog.text
    assert "RAW-" not in "\n".join(line for line in caplog.text.splitlines() if "http://testserver" not in line)
    # 등록하면 다음 읽기부터 사라진다.
    provider.errors = {}
    app.state.my_car.hyundai.transport = httpx.MockTransport(answer)
    state = _again(api, app)
    assert state["notice"] is None and [car["failed"] for car in state["cars"]] == [[], []]


def test_warning_answer_without_a_status_is_unknown(api, app, provider):
    """200으로 답하면서 켜짐 여부를 빼기도 한다. 꺼진 것으로 보지 않는다."""
    answer = provider.respond

    async def no_status(request):
        return httpx.Response(200, json={"msgId": "1"}) if "/warning/" in request.url.path else await answer(request)

    app.state.my_car.hyundai.transport = httpx.MockTransport(no_status)
    state = _connect(api)
    assert state["notice"] is None
    assert [(car["warnings"], car["warnings_unknown"]) for car in state["cars"]] == [(None, True)] * 2


def test_failed_read_keeps_the_last_value_but_missing_data_clears_it(api, app, provider):
    _connect(api)
    old = datetime.now(timezone.utc) - timedelta(minutes=11)
    _age(app, read_at=old)
    provider.errors = {"dte": (500, "5001"), "tirePressure": (500, "5001")}
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state["notice"] == "read_failed"
    assert state["cars"][0]["range_km"] == 312 and state["cars"][0]["range_at"]
    assert (state["cars"][0]["warnings"], state["cars"][0]["warnings_unknown"]) == ([], True)  # 하나라도 모르면 "없음"이 아니다.
    _age(app, read_at=old)
    provider.errors = {"dte": (404, "4045")}
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state["notice"] is None
    assert state["cars"][0]["range_km"] is state["cars"][0]["range_at"] is None
    _age(app, read_at=old)
    provider.errors = {"carlist": (403, "5005")}
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state == {"state": "connected", "notice": "consent", "listed": False, "reading": False, "cars": []}
    assert _db(app, select(func.count()).select_from(MyCarVehicle))[0][0] == 0
    # 다시 동의하면 이어서 읽는다.
    _age(app, read_at=old)
    provider.errors = {}
    state = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
    assert state["notice"] is None and [car["range_km"] for car in state["cars"]] == [312, 312]


def test_withdrawn_consent_clears_the_stored_values_of_the_car(api, app, provider):
    provider.lit = {"tirePressure"}
    _connect(api)
    _age(app, read_at=None)
    # 동의가 없다는 답과 일시 오류가 섞여 와도 앞의 값을 두지 않는다.
    provider.errors = {"dte": (403, "5005"), "odometer": (500, "5001"), "battery": (403, "5005"), "charging": (500, "5001"),
                       "tirePressure": (403, "5005")}
    state = api.get("/v1/my-car/ev", headers=_headers("ev")).json()
    assert state["notice"] == "consent" and [car["name"] for car in state["cars"]] == ["초록 차", "하늘 차"]
    for car in state["cars"]:
        assert {name: value for name, value in car.items() if name not in ("id", "name", "kind", "primary")} == {
            "fuel": None, "range_km": None, "range_at": None, "odometer_km": None, "odometer_at": None,
            "battery_percent": None, "battery_at": None, "plug": None, "charging": None, "charge_at": None,
            "warnings": [], "warnings_unknown": True, "failed": []}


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
    # 만료된 연결도 끊거나 다시 연결할 때 한 번 더 지워 본다. 더 쓸 수 없는 연결이면 다시 연결할 때는 알리지 않는다.
    provider.token_error, provider.forms, answer = None, [], provider.respond

    async def dead(request):
        if b"refresh_token" in request.content and b"grant_type=refresh_token" in request.content:
            return httpx.Response(400, json={"errCode": "4003"})
        return await answer(request)

    provider.rejected_revokes = {"ACCESS-2": (401, "4011")}
    app.state.my_car.hyundai.transport = httpx.MockTransport(dead)
    again = _connect(api)
    assert again["state"] == "connected" and (again["cars"][0]["id"], again["cars"][0]["fuel"]) == (car, "D047")


def test_ending_an_expired_connection_is_tried_and_told(api, app, provider):
    _connect(api)
    _age(app, expired=True)
    provider.forms.clear()
    assert api.delete("/v1/my-car/fuel", headers=_headers("fuel")).json() == {"revoked": True}
    assert [form["grant_type"] for form in provider.forms] == ["delete"]
    _connect(api)
    _age(app, expired=True, access_expires_at=datetime.now(timezone.utc))
    provider.token_error = {"errCode": "4003"}
    assert api.delete("/v1/my-car/fuel", headers=_headers("fuel")).json() == {"revoked": False}
    assert _nothing_left(app)


def test_wrong_client_secret_is_not_an_expired_login(api, app, provider, test_settings, caplog, capsys):
    """Secret이 틀리면 갱신도 해지도 401이다. 사용자의 연결을 만료로 굳히거나 해지했다고 답하지 않는다."""
    _connect(api)
    _age(app, access_expires_at=datetime.now(timezone.utc))
    provider.wrong_client = True
    state = _again(api, app)
    assert (state["state"], state["notice"], state["cars"][0]["range_km"]) == ("connected", "read_failed", 312)
    assert "my_car_read_failed kind=client code=4010" in caplog.text
    provider.wrong_client = False
    assert _again(api, app)["notice"] is None
    provider.wrong_client = True
    assert api.delete("/v1/my-car/fuel", headers=_headers("fuel")).json() == {"revoked": False}
    provider.wrong_client = False
    _connect(api)
    provider.wrong_client = True
    settings = _configured(test_settings).model_copy(update={"transport_my_car_allowed_users": ""})
    assert asyncio.run(my_car_service.main(settings, ["remove-unlisted"],
                                           transport=httpx.MockTransport(provider.respond))) == 1
    assert capsys.readouterr().out.strip() == "removed=1 unconfirmed=1"


def test_wrong_encryption_key_does_not_end_the_connection(api, app, provider, test_settings):
    before = _connect(api)
    provider.forms.clear()
    with TestClient(_reopen(test_settings, provider, Fernet.generate_key().decode())) as wrong:
        state = _again(wrong, app)
        assert (state["state"], state["notice"]) == ("connected", "read_failed")
        assert [car["range_km"] for car in state["cars"]] == [312, 312]
    # 토큰은 풀리는데 차만 풀리지 않아도 차와 고른 값을 지우지 않는다.
    sealed = _db(app, select(MyCarVehicle.id, MyCarVehicle.provider_id))
    _db(app, update(MyCarVehicle).values(provider_id="broken"))
    assert [car["id"] for car in _again(api, app)["cars"]] == [car["id"] for car in before["cars"]]
    for key, value in sealed:
        _db(app, update(MyCarVehicle).where(MyCarVehicle.id == key).values(provider_id=value))
    state = _again(api, app)
    assert state["notice"] is None and [car["id"] for car in state["cars"]] == [car["id"] for car in before["cars"]]
    assert provider.forms == []
    assert api.delete("/v1/my-car/fuel", headers=_headers("fuel")).json() == {"revoked": True}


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
    assert change({"id": uuid4()}, {"primary": True}).status_code == 410


def test_sold_car_disappears(api, app, provider):
    _connect(api)
    provider.cars = provider.cars[1:]
    _age(app, read_at=None)
    cars = api.get("/v1/my-car/ev", headers=_headers("ev")).json()["cars"]
    assert [(car["name"], car["primary"]) for car in cars] == [("하늘 차", True)]


def _nothing_left(app) -> bool:
    return not any(_db(app, select(func.count()).select_from(table))[0][0]
                   for table in (MyCarConnection, MyCarVehicle, MyCarGrant))


@pytest.mark.parametrize("outages,revoked,calls", [(0, True, 1), (2, True, 3), (9, False, 3)])
def test_disconnect_deletes_everything_and_tells_whether_it_was_revoked(api, app, provider, caplog, outages, revoked, calls):
    _connect(api)
    provider.revoke_outages = outages
    done = api.delete("/v1/my-car/ev", headers=_headers("ev"))
    assert (done.status_code, done.json(), done.headers["cache-control"]) == (
        200, {"revoked": revoked}, "private, no-store")
    assert [form["access_token"] for form in provider.forms if form["grant_type"] == "delete"] == ["ACCESS-1"] * calls
    assert _nothing_left(app) and "ACCESS-1" not in caplog.text
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["state"] == "none"
    assert api.delete("/v1/my-car/ev", headers=_headers("ev")).json() == {"revoked": True}


@pytest.mark.parametrize("status,code", [(401, "4011"), (400, "4011")])
def test_disconnect_renews_a_token_rejected_before_its_time(api, app, provider, status, code):
    _connect(api)
    provider.rejected_revokes = {"ACCESS-1": (status, code)}
    provider.forms.clear()
    assert api.delete("/v1/my-car/fuel", headers=_headers("fuel")).json() == {"revoked": True}
    assert [(form["grant_type"], form.get("access_token") or form.get("refresh_token")) for form in provider.forms] == [
        ("delete", "ACCESS-1"), ("refresh_token", "REFRESH-1"), ("delete", "ACCESS-2")]


def test_removed_user_can_still_end_the_connection(api, app, provider):
    _connect(api)
    app.state.my_car.allowed = frozenset({STRANGER})
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).status_code == 404
    assert api.post("/v1/my-car/fuel/refresh", headers=_headers("fuel")).status_code == 404
    assert api.delete("/v1/my-car/fuel", headers=_headers("fuel")).json() == {"revoked": True}
    assert _nothing_left(app)
    # 끊을 것이 없으면 기능이 있다는 표시도 없다.
    assert api.delete("/v1/my-car/fuel", headers=_headers("fuel")).status_code == 404


def test_disconnecting_while_connecting_leaves_nothing(api, app, provider):
    service, ticket, provider.delay = app.state.my_car, _ticket(api), 0.1

    async def both():
        connecting = asyncio.create_task(service.finish(Caller(OWNER, "fuel"), ticket))
        await asyncio.sleep(0.05)
        await service.disconnect(OWNER)
        with pytest.raises(HTTPException) as error:
            await connecting
        return error.value.status_code

    assert api.portal.call(both) == 409
    # 그사이 받은 토큰도 남기지 않는다.
    assert [(form["grant_type"], form.get("access_token")) for form in provider.forms] == [
        ("authorization_code", None), ("delete", "ACCESS-1")]
    assert _nothing_left(app)


def test_connecting_again_revokes_the_old_token_and_hides_the_old_cars(api, app, provider):
    car = _connect(api)["cars"][0]["id"]
    api.patch(f"/v1/my-car/fuel/cars/{car}", headers=_headers("fuel"), json={"fuel": "D047"})
    old = _db(app, select(MyCarConnection.id))[0][0]
    provider.forms.clear()
    provider.errors["carlist"] = (500, "9999")
    assert _finish(api) == FIRST | {"notice": "read_failed"}
    assert [(form["grant_type"], form.get("access_token")) for form in provider.forms] == [
        ("delete", "ACCESS-1"), ("authorization_code", None)]
    assert api.patch(f"/v1/my-car/fuel/cars/{car}", headers=_headers("fuel"), json={"fuel": "B027"}).status_code == 410
    # 앞 연결로 하던 읽기가 늦게 끝나도 새 연결에 쓰지 않는다.
    provider.errors.clear()
    api.portal.call(app.state.my_car._load, old)
    assert api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["listed"] is False
    # 같은 차가 오면 고른 값이 이어진다.
    _age(app, read_at=None)
    cars = api.get("/v1/my-car/fuel", headers=_headers("fuel")).json()["cars"]
    assert (cars[0]["id"], cars[0]["fuel"], len(cars)) == (car, "D047", 2)


def test_connecting_again_tells_when_the_old_token_was_not_revoked(api, provider):
    _connect(api)
    provider.revoke_outages = 9
    state = _finish(api)
    assert state["previous_revoked"] is False and state["state"] == "connected" and len(state["cars"]) == 2


def test_bad_input_is_neither_stored_nor_echoed(api):
    answer = api.post("/v1/my-car/fuel/finish", headers=_headers("fuel"), json={"code": "RAW-TICKET"})
    assert (answer.status_code, answer.headers["cache-control"]) == (422, "private, no-store")
    assert "RAW-TICKET" not in answer.text


@pytest.mark.parametrize("command,users,left", [
    ("remove-unlisted", "", 0), ("remove-unlisted", str(OWNER), 1), ("remove-all", str(OWNER), 0), ("remove-all", "", 0)])
def test_command_ends_the_remaining_connections(api, app, provider, test_settings, capsys, command, users, left):
    """기능을 끄면 저절로 도는 정리도 멈춘다. 그때와 복원하기 전에 남은 연결을 명령으로 끊는다."""
    _connect(api)
    provider.forms.clear()
    settings = _configured(test_settings).model_copy(update={"transport_my_car_allowed_users": users})

    def run(*argv: str) -> tuple[int, str]:
        code = asyncio.run(my_car_service.main(settings, [command, *argv],
                                               transport=httpx.MockTransport(provider.respond)))
        return code, capsys.readouterr().out.strip()

    gone = 1 - left
    assert run("--check") == (gone, f"pending={gone}") and not provider.forms
    assert run() == (0, f"removed={gone} unconfirmed=0")
    assert len(provider.forms) == gone
    assert run("--check") == (0, "pending=0")
    assert _db(app, select(func.count()).select_from(MyCarConnection))[0][0] == left


def _run_keys(test_settings, keys: str | None, *argv: str) -> int:
    settings = test_settings.model_copy(update={"transport_my_car_encryption_key": _secret(keys) if keys else None})
    engine = create_sync_engine(settings.database_url)
    try:
        return my_car_keys.main(engine, my_car_keys.MyCarCipher.load(settings), ["rotate", *argv])
    finally:
        engine.dispose()


def _reopen(test_settings, provider, keys: str):
    settings = _configured(test_settings).model_copy(update={"transport_my_car_encryption_key": _secret(keys)})
    opened = create_app(settings)
    opened.state.my_car._login_engine = create_async_engine(settings.database_url, poolclass=NullPool)
    opened.state.my_car.hyundai.transport = httpx.MockTransport(provider.respond)
    return opened


def test_key_rotation_covers_tokens_and_cars(api, app, provider, test_settings, capsys):
    """옛 키를 지운 뒤에도 차가 이어지고 현대자동차의 연결을 끊을 수 있어야 한다."""
    before = _connect(api)
    new = Fernet.generate_key().decode()
    assert _run_keys(test_settings, None, "--check") == 1
    assert "TRANSPORT_MY_CAR_ENCRYPTION_KEY" in capsys.readouterr().err
    assert _run_keys(test_settings, f"{KEY},{new}", "--check") == 0
    for argv, code, out in ((["--check"], 1, "pending=4 unreadable=0"), ([], 0, "rotated=4 unreadable=0"),
                            (["--check"], 0, "pending=0 unreadable=0")):
        capsys.readouterr()
        assert _run_keys(test_settings, f"{new},{KEY}", *argv) == code
        assert capsys.readouterr().out.strip() == out
    assert _run_keys(test_settings, new, "--check") == 0
    assert _run_keys(test_settings, KEY, "--check") == 1
    with TestClient(_reopen(test_settings, provider, new)) as client:
        _age(app, read_at=None)
        provider.forms.clear()
        after = client.get("/v1/my-car/fuel", headers=_headers("fuel")).json()
        assert [car["id"] for car in after["cars"]] == [car["id"] for car in before["cars"]]
        assert client.delete("/v1/my-car/fuel", headers=_headers("fuel")).json() == {"revoked": True}
    assert [(form["grant_type"], form["access_token"]) for form in provider.forms] == [("delete", "ACCESS-1")]


def test_ciphertext_moved_to_another_user_does_not_open(api, app, provider, test_settings):
    _connect(api)
    stranger = _db(app, select(MyCarConnection.__table__))[0]._asdict() | {"id": UUID(int=7), "user_id": STRANGER}
    _db(app, insert(MyCarConnection).values(**stranger))
    cipher = app.state.my_car._cipher
    for name in ("access_token", "refresh_token"):
        assert cipher.open(OWNER, stranger[name])
        with pytest.raises(SecretDecryptError):
            cipher.open(STRANGER, stranger[name])
    app.state.my_car.allowed = frozenset({OWNER, STRANGER})
    _age(app, read_at=None)
    provider.calls.clear()
    moved = api.get("/v1/my-car/fuel", headers=_headers("fuel", STRANGER)).json()
    assert (moved["state"], moved["notice"], moved["cars"], provider.calls) == ("connected", "read_failed", [], [])
    assert _run_keys(test_settings, KEY, "--check") == 1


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


@pytest.mark.parametrize("sent,expected", [
    ("20251203020500", datetime(2025, 12, 3, 11, 5)),
    ("20251203145959", datetime(2025, 12, 3, 23, 59, 59)),
    ("20251203150000", datetime(2025, 12, 4, 0, 0)),
    ("20251231213000", datetime(2026, 1, 1, 6, 30))])
def test_odometer_time_is_utc(provider, sent, expected):
    """UTC 저녁은 한국의 다음 날이다."""
    api = Hyundai("a", "b", "c")
    api.transport, provider.valid = httpx.MockTransport(provider.respond), {"T"}
    provider.body["odometer"] = {"odometers": [{"timestamp": sent, "value": 10, "unit": 1}]}
    at = asyncio.run(api.odometer("T", "id")).at
    assert at is not None and at.astimezone(KST).replace(tzinfo=None) == expected


@pytest.mark.parametrize("ahead,kept", [(timedelta(minutes=4), True), (timedelta(minutes=6), False), (timedelta(hours=9), False)])
def test_odometer_time_in_the_future_is_dropped(provider, ahead, kept):
    """누적 거리의 시각도 한국 시각으로 보내는 차가 있으면 9시간 앞선다. 거리는 남긴다."""
    api = Hyundai("a", "b", "c")
    api.transport, provider.valid = httpx.MockTransport(provider.respond), {"T"}
    at = datetime.now(timezone.utc).replace(microsecond=0) + ahead
    provider.body["odometer"] = {"odometers": [{"timestamp": at.strftime("%Y%m%d%H%M%S"), "value": 10, "unit": 1}]}
    reading = asyncio.run(api.odometer("T", "id"))
    assert (reading.value, reading.at) == (10, at if kept else None)


def test_plug_in_hybrid_uses_the_total_range(provider):
    api = Hyundai("a", "b", "c")
    api.transport, provider.valid = httpx.MockTransport(provider.respond), {"T"}
    provider.body["dte"] |= {"value": 40, "phevTotalValue": 620, "phevTotalUnit": 1}
    assert asyncio.run(api.driving_range("T", "id")).value == 620


def test_provider_error_kinds(provider):
    api = Hyundai("a", "b", "c")
    api.transport, provider.valid = httpx.MockTransport(provider.respond), {"T"}
    for status, code, kind in ((401, "4011", "auth"), (403, "5005", "consent"), (404, "4045", "no_data"),
                               (200, "4046", "no_data"), (405, "4051", "unregistered"), (500, "9999", "unavailable"),
                               (302, "", "unavailable")):
        provider.errors["dte"] = (status, code)
        with pytest.raises(HyundaiError) as error:
            asyncio.run(api.driving_range("T", "id"))
        assert error.value.kind == kind


@pytest.mark.parametrize("status,body,kind", [
    (401, {"errCode": "4010"}, "client"), (401, {}, "client"), (401, {"error": "invalid_client"}, "client"),
    (401, {"errCode": "4011"}, "auth"), (401, {"errCode": "4012"}, "auth"), (400, {"errCode": "4003"}, "auth"),
    (400, {}, "auth"), (503, {"errCode": "5001"}, "unavailable")])
def test_token_error_kinds(status, body, kind):
    api = Hyundai("a", "b", "c")
    api.transport = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    with pytest.raises(HyundaiError) as error:
        asyncio.run(api.refresh("R"))
    assert error.value.kind == kind
