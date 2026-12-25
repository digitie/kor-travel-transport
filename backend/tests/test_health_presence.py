"""/health는 프로세스만 보고 DB를 읽지 않는다. DB는 /readyz가 본다."""
import asyncio

import httpx

from app.core.config import Settings
from app.main import create_app
from app.services import export_references


def _health_app(tmp_path):
    app = create_app(Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'health-only.sqlite3'}",
        seed_sample_data=False, enable_scheduler=False, release_sha="health-test",
    ))
    class NoDatabase:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def scalar(self, *_):
            raise OSError("private-host")

    app.state.session_factory, app.state.transport_store = NoDatabase, None
    return app


def test_health_never_reads_the_database(tmp_path):
    app = _health_app(tmp_path)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            response, ready = await client.get("/health"), await client.get("/readyz")
        assert response.status_code == 200
        assert response.json() == {
            "status": "ok", "release_sha": "health-test",
            "reference_payload_fingerprint": export_references.REFERENCE_PAYLOAD_FINGERPRINT,
            "reference_artifacts": "enabled",
        }
        assert len(response.json()["reference_payload_fingerprint"]) == 64
        # 같은 앱에서 DB를 보는 경로는 실패한다.
        assert ready.status_code == 503 and "private-host" not in ready.text
    asyncio.run(scenario())


def test_request_validation_problem_hides_raw_input(tmp_path):
    app = _health_app(tmp_path)

    @app.get("/validation-check")
    async def check(count: int):
        return count

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get("/validation-check?count=private-marker")
        assert response.status_code == 422
        assert response.headers["content-type"].startswith("application/problem+json")
        error = response.json()["detail"][0]
        assert error["loc"] == ["query", "count"]
        assert set(error) == {"loc", "type", "msg"}
        assert "private-marker" not in response.text

    asyncio.run(scenario())
