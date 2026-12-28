import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.time_utils import now_utc, serialize_utc, to_seoul
from app.db.session import create_engine_and_session_factory, init_database
from app.models import CollectionRun, GeneralRailQuerySnapshot
from app.schemas import GeneralRailTimetableResponse
from app.services.general_rail_collection import GeneralRailCollectionService, TRIGGER
from app.services.provider_status import provider_status
from app.services.general_rail_storage import save_general_rail
from test_general_rail_api import FakeTrain, fake_client


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_periodic_refresh_persists_and_keeps_last_good_on_failure(test_settings, failed):
    now = now_utc()
    day = to_seoul(now).date()
    key = json.dumps(["NAT010000", "NAT014445", day.isoformat(), None], separators=(",", ":"))
    train = FakeTrain()
    original = train.timetable_list
    async def fetch(**params):
        if failed:
            raise RuntimeError("private-provider-error")
        return await original(**params)
    train.timetable_list = fetch
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    await init_database(engine)
    service = GeneralRailCollectionService(test_settings.model_copy(update={"data_go_kr_service_key":"fake"}), client_factory=fake_client(train))
    async with factory() as session:
        previous = now - timedelta(hours=73)
        await save_general_rail(session, "timetable", key, GeneralRailTimetableResponse(fetched_at=previous,
            service_date=day, departure_station_id="NAT010000", arrival_station_id="NAT014445", total=0, items=[]))
        result = await service.collect(session)
        run = await session.scalar(select(CollectionRun).where(CollectionRun.trigger == TRIGGER))
        assert result["status"] == ("failed" if failed else "success"), run.error_message
        stored = await session.get(GeneralRailQuerySnapshot, ("timetable", key), populate_existing=True)
        assert len(stored.response_json["items"]) == (0 if failed else 1)
        assert (await service.collect(session))["status"] == "skipped"
        run = await session.scalar(select(CollectionRun).where(CollectionRun.trigger == TRIGGER))
        assert "private-provider-error" not in (run.error_message or "")
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(("codes", "expected"), [
    (["04"], None),
    (["01", "02"], "02"),
    (["22"], "22"),
    (["30"], "30"),
    (["private-result"], "unknown"),
])
async def test_provider_retry_and_safe_diagnostics(test_settings, monkeypatch, codes, expected):
    from unittest.mock import AsyncMock

    from datagokr.exceptions import ApiErrorResponse

    from app.services import general_rail_collection as rail

    sleep = AsyncMock()
    monkeypatch.setattr(rail, "sleep", sleep, raising=False)
    train = FakeTrain()
    original = train.timetable_list
    calls = []

    async def fetch(**params):
        calls.append(params)
        if len(calls) <= len(codes):
            raise ApiErrorResponse(codes[len(calls) - 1], "private-message", {"key": "private-key"})
        return await original(**params)

    train.timetable_list = fetch
    service = GeneralRailCollectionService(
        test_settings.model_copy(update={"data_go_kr_service_key": "fake"}), client_factory=fake_client(train),
    )
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    await init_database(engine)
    now = now_utc()
    day = to_seoul(now).date()
    key = json.dumps(["NAT010000", "NAT014445", day.isoformat(), None], separators=(",", ":"))
    async with factory() as session:
        await save_general_rail(session, "timetable", key, GeneralRailTimetableResponse(
            fetched_at=now - timedelta(hours=73), service_date=day, departure_station_id="NAT010000",
            arrival_station_id="NAT014445", total=0, items=[],
        ))
        result = await service.collect(session)
        run = await session.scalar(select(CollectionRun).where(CollectionRun.trigger == TRIGGER))
        stored = await session.get(GeneralRailQuerySnapshot, ("timetable", key), populate_existing=True)
        assert result["status"] == ("failed" if expected else "success")
        assert result.get("provider_result_code") == expected
        assert len(stored.response_json["items"]) == (0 if expected else 1)
        assert "private" not in str(result) + str(run.error_message)
        assert run.error_message == ("ApiErrorResponse" if expected else None)
        retried = codes[0] in ("01", "04")
        assert calls == [calls[0]] * (2 if retried else 1)
        assert sleep.await_count == int(retried)
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("previous_run", [True, False])
async def test_periodic_refresh_uses_seoul_day_for_run_and_routes(test_settings, monkeypatch, previous_run):
    from app.services import general_rail_collection as rail

    midnight = to_seoul(now_utc()).replace(hour=0, minute=0, second=0, microsecond=0)
    scheduled = midnight + timedelta(hours=2, minutes=31, seconds=8)
    previous = scheduled - timedelta(days=3) + timedelta(seconds=17)
    monkeypatch.setattr(rail, "now_utc", lambda: serialize_utc(scheduled))
    train = FakeTrain()
    settings = test_settings.model_copy(update={"data_go_kr_service_key": "fake"})
    service = GeneralRailCollectionService(settings, client_factory=fake_client(train))
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    async with factory() as session:
        if previous_run:
            session.add(CollectionRun(trigger=TRIGGER, status="success", started_at=previous, finished_at=previous))
        # 3일 전보다 17초 이르게 시작해도 갱신한다. 이틀 전 조회된 경로는 건너뛴다.
        for grade, fetched_at in [(None, previous), ("0A", midnight - timedelta(days=2))]:
            key = json.dumps(["NAT010000", "NAT014445", midnight.date().isoformat(), grade], separators=(",", ":"))
            await save_general_rail(session, "timetable", key, GeneralRailTimetableResponse(
                fetched_at=fetched_at, service_date=midnight.date(), departure_station_id="NAT010000",
                arrival_station_id="NAT014445", total=0, items=[],
            ))
        result = await service.collect(session)
        assert result["status"] == "success"
        assert result["stored_route_count"] == 1
        assert [call["train_grade_code"] for call in train.calls] == [None]
        # 3일째 한국 자정 직전까지는 재실행하지 않는다.
        late = midnight + timedelta(days=3) - timedelta(seconds=1)
        monkeypatch.setattr(rail, "now_utc", lambda: serialize_utc(late))
        assert (await service.collect(session))["status"] == "skipped"
        status = await provider_status(session, settings)
        item = next(item for item in status.items if item.source == "general_rail_timetable")
        assert item.interval_seconds == 3 * 86400
        assert item.next_due_at == midnight + timedelta(days=3)
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_success", [True, False])
async def test_failed_timetable_run_retries_next_seoul_day(test_settings, monkeypatch, prior_success):
    from app.services import general_rail_collection as rail

    midnight = to_seoul(now_utc()).replace(hour=0, minute=0, second=0, microsecond=0)
    failed_at = midnight - timedelta(hours=1)
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    await init_database(engine)
    train = FakeTrain()
    service = GeneralRailCollectionService(
        test_settings.model_copy(update={"data_go_kr_service_key": "fake"}), client_factory=fake_client(train),
    )
    async with factory() as session:
        if prior_success:
            old_success = midnight - timedelta(days=4)
            session.add(CollectionRun(trigger=TRIGGER, status="success", started_at=old_success, finished_at=old_success))
        session.add(CollectionRun(trigger=TRIGGER, status="failed", started_at=failed_at, finished_at=failed_at))
        # 실패 전에 이미 저장한 경로와 갱신하지 못한 경로를 구분한다.
        for grade, fetched_at in [(None, midnight - timedelta(days=4)), ("0A", failed_at)]:
            key = json.dumps(["NAT010000", "NAT014445", midnight.date().isoformat(), grade], separators=(",", ":"))
            await save_general_rail(session, "timetable", key, GeneralRailTimetableResponse(
                fetched_at=fetched_at, service_date=midnight.date(), departure_station_id="NAT010000",
                arrival_station_id="NAT014445", total=0, items=[],
            ))
        monkeypatch.setattr(rail, "now_utc", lambda: serialize_utc(midnight) - timedelta(seconds=1))
        assert (await service.collect(session))["status"] == "skipped"
        status = await provider_status(session, service.settings)
        item = next(item for item in status.items if item.source == "general_rail_timetable")
        assert item.next_due_at == midnight
        monkeypatch.setattr(rail, "now_utc", lambda: serialize_utc(midnight))
        assert (await service.collect(session))["status"] == "success"
        assert [call["train_grade_code"] for call in train.calls] == [None]
    await engine.dispose()
