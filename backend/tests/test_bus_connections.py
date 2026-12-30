import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from datagokr.models import TagoBusTimetable
from read_client import ReadClient as TestClient

from app.core.time_utils import now_utc, to_seoul
from app.main import create_app
from app.models import BusTerminalReference
from app.schemas import BusTimetableItem, BusTimetableResponse
from app.services.bus_timetable_storage import save_bus_timetable


def test_stored_bus_connections_work_in_both_directions_without_inventing_missing_routes(test_settings, monkeypatch):
    # 최신 빈 시간표가 연결 한도를 먼저 채워 실제 노선을 가리면 안 된다.
    monkeypatch.setattr("app.main.MAX_BUS_CONNECTIONS", 1)
    with TestClient(create_app(test_settings.model_copy(update={"seed_sample_data": False}))) as client:
        today = to_seoul(now_utc()).date()
        async def seed():
            async with client.app.state.session_factory() as session:
                for identifier in ("A", "B", "C"):
                    session.add(BusTerminalReference(source="data_go_kr_tago", service_type="express", terminal_id=identifier,
                        terminal_name=f"터미널 {identifier}", first_seen_at=now_utc(), last_seen_at=now_utc()))
                await session.commit()
                for departure, arrival, items in [("A", "B", [BusTimetableItem(departure_planned_time="1000")]), ("A", "C", [])]:
                    await save_bus_timetable(session, BusTimetableResponse(service_type="express", departure_terminal_id=departure,
                        arrival_terminal_id=arrival, service_date=today, fetched_at=now_utc(), items=items), None)
        asyncio.run(seed())
        params = {"service_type": "express", "terminal_id": "A", "date": today.isoformat(), "direction": "departure"}
        result = client.get("/v1/transport/bus/connections", params=params)
        assert result.status_code == 200
        assert result.json()["coverage"] == "stored_routes"
        assert result.json()["truncated"] is False
        assert [row["terminal_id"] for row in result.json()["items"]] == ["B"]
        params.update(terminal_id="B", direction="arrival")
        assert [row["terminal_id"] for row in client.get("/v1/transport/bus/connections", params=params).json()["items"]] == ["A"]
        params["service_type"] = "intercity"
        assert client.get("/v1/transport/bus/connections", params=params).json()["items"] == []


@pytest.mark.parametrize("service_type", ["express", "intercity"])
def test_bus_catalog_to_timetable_and_stored_connections(client, service_type):
    today = to_seoul(now_utc()).date()
    other = "intercity" if service_type == "express" else "express"

    async def seed():
        async with client.app.state.session_factory() as session:
            now = now_utc()
            # 같은 코드가 있어도 다른 종류의 터미널에서 좌표를 가져오면 안 된다.
            for kind in (service_type, other):
                for code in ("001", "002"):
                    located = (code == "001") == (kind == service_type)
                    session.add(BusTerminalReference(
                        source="data_go_kr_tago", service_type=kind, terminal_id=code,
                        terminal_name=f"{kind}-{code}", first_seen_at=now, last_seen_at=now,
                        longitude=128.8 if located else None, latitude=37.7 if located else None,
                        location_source="vworld_place" if located else None,
                    ))
            await session.commit()

    asyncio.run(seed())
    base = "/v1/transport/bus/"
    query = {"service_type": service_type, "date": today.isoformat()}
    params = {**query, "terminal_id": "001", "direction": "departure"}
    catalog = client.get(base + "terminals", params={"service_type": service_type}).json()["items"]
    assert [(t["terminal_id"], t["longitude"]) for t in catalog] == [("001", 128.8), ("002", None)]
    assert not client.get(base + "connections", params=params).json()["items"]

    class Provider:
        def __init__(self, **_kwargs):
            setattr(self, f"{service_type}_bus", self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def timetable_list(self, **kwargs):
            assert kwargs["departure_terminal_id"] == "001"
            assert kwargs["arrival_terminal_id"] == "002"
            assert kwargs["departure_date"] == today
            return SimpleNamespace(total_count=1, items=[TagoBusTimetable.model_validate({
                "depPlandTime": today.strftime("%Y%m%d") + "1300", "charge": 15000,
            })])

    client.app.state.settings.data_go_kr_service_key = "test-key"
    with patch("app.main.DataGoKrClient", Provider):
        trip = client.get(base + "timetable", params={
            **query, "departure_terminal_id": "001", "arrival_terminal_id": "002",
        })
        assert trip.status_code == 200
        assert trip.json()["items"][0]["adult_fare"] == 15000

    client.app.state.bus_timetable_cache.clear()
    with patch("app.main.DataGoKrClient", side_effect=AssertionError("연결 조회에서 원천 호출 금지")):
        [arrival] = client.get(base + "connections", params=params).json()["items"]
        assert (arrival["terminal_id"], arrival["latitude"]) == ("002", None)
        reverse = {**params, "terminal_id": "002", "direction": "arrival"}
        [departure] = client.get(base + "connections", params=reverse).json()["items"]
        assert (departure["terminal_id"], departure["latitude"]) == ("001", 37.7)
        assert not client.get(base + "connections", params={**params, "service_type": other}).json()["items"]
