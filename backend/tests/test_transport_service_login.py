"""전용 로그인 경계가 기존 관리자·공개 읽기 처리보다 먼저 동작한다."""

from fastapi.testclient import TestClient

from app.main import create_app


def test_login_fails_closed_without_settings(monkeypatch):
    monkeypatch.delenv("TRANSPORT_MAP_AUTH_DATABASE_URL", raising=False)
    app = create_app()
    # DB나 수집기 수명주기를 시작하지 않아도 인증 요청은 별도로 처리한다.
    client = TestClient(app)
    for path in (
        "/map-auth/fuel/session", "/map-auth/ev/check", "/map-auth/fuel-android/session",
        "/map-auth/parking/session", "/map-auth/parking/check",
    ):
        response = client.get(path)
        assert response.status_code == 503
        assert response.content == b""
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
    assert client.get("/map-auth/forest/check").status_code == 401
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/not-a-login-route").status_code == 404


def test_transport_callback_requires_one_matching_gateway(monkeypatch):
    monkeypatch.delenv("TRANSPORT_MAP_AUTH_DATABASE_URL", raising=False)
    client = TestClient(create_app())
    for state, gateway in (("fuel", "fuel"), ("fuel-android", "fuel"), ("ev", "ev"), ("parking", "parking")):
        url = "/auth/oauth/google/callback?state=map." + state + "." + "a" * 43
        header = "X-KT-Login-Callback"
        assert client.get(url).status_code == 401
        assert client.get(url, headers={header: "fuel" if gateway != "fuel" else "ev"}).status_code == 401
        assert client.get(url, headers=[(header, gateway)] * 2).status_code == 401
        # 일치하는 콜백만 설정 검사까지 도달한다.
        assert client.get(url, headers={header: gateway}).status_code == 503


def test_shared_login_cannot_be_reached_from_lan(monkeypatch):
    from app.core.config import Settings

    monkeypatch.delenv("TRANSPORT_MAP_AUTH_DATABASE_URL", raising=False)
    app = create_app(Settings(transport_login_loopback_only=True))
    remote = TestClient(app, client=("192.0.2.8", 5000))
    local = TestClient(app, client=("127.0.0.1", 5000))
    forged = {"x-forwarded-for": "127.0.0.1", "x-kt-login-callback": "parking"}
    for path in ("/map-auth/parking/check", "/map-auth/ev/session", "/map-auth/fuel-android/session",
                 "/auth/oauth/google/callback?state=map.parking." + "a" * 43):
        assert remote.get(path, headers=forged).status_code == 404
        assert local.get(path, headers=forged).status_code == 503
    assert remote.get("/health").status_code == 200
