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
        "/auth/oauth/google/callback?state=map.ev." + "a" * 43,
    ):
        response = client.get(path)
        assert response.status_code == 503
        assert response.content == b""
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
    assert client.get("/map-auth/forest/check").status_code == 401
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/not-a-login-route").status_code == 404
