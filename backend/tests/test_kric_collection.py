from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kric import StationCodeInfo, KricAuthError, KricNoDataError, KricRateLimitError, KricServerError
from sqlalchemy import func, select

from app.core.time_utils import SEOUL_TZ
from app.db.session import create_engine_and_session_factory, init_database
from app.models import CollectionRun, KricRouteSnapshot, KricStationCode, KricStationMappingRegistry, KricTimetableSnapshot, KricTimetableAttempt, RailServiceDay, RailStationReference
from app.services.kric_collection import KricTimetableCollectionService, TRIGGER, kric_lease, refresh_slots, slot_started
from app.services.rail_timetable import stored_rail_timetables


def code(station="0312", name="테스트역", line="03"):
    return StationCodeInfo(rail_operator_code="S1", rail_operator_name="운영기관", line_code=line,
        line_name="3호선", station_code=station, station_name=name)


@pytest.mark.asyncio
async def test_next_hour_continues_missing_stations_without_repeating_daily_attempts(test_settings, monkeypatch):
    clock = [datetime(2026, 11, 1, 3, 0, 20, tzinfo=UTC)]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled":True,"kric_service_key":"fake","kric_timetable_max_calls":2})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    fake = FakeClient()
    fetch = AsyncMock(return_value=((code(), code("0313", "다른역")), None))
    service = KricTimetableCollectionService(settings, code_fetcher=fetch, client_factory=lambda *a,**kw:fake, sleep=AsyncMock())
    async with factory() as session:
        await service.collect(session)
        first = {(row["station_code"],row["day_code"]) for row in fake.calls}
        clock[0] += timedelta(hours=1, seconds=-10)
        await service.collect(session)
        second = {(row["station_code"],row["day_code"]) for row in fake.calls[2:]}
        assert len(first)==2 and len(second)==2 and first.isdisjoint(second)
        assert await session.scalar(select(func.count()).select_from(KricTimetableSnapshot)) == 4
        fetch.assert_awaited_once()  # 코드 파일은 하루 한 번만 갱신한다.
    await engine.dispose()


def place(now, name="테스트역", operator="운영기관"):
    return RailStationReference(source="kric_public_file", identity_key=f"{operator}/{name}",
        rail_operator_name=operator, operating_line_name="3호선", station_name=name,
        first_seen_at=now, last_seen_at=now)


class FakeClient:
    def __init__(self, *args, **kwargs):
        self.calls = []
        self.fail_at = None
        self.wrong_identity = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def get_station_timetable(self, **params):
        self.calls.append(params)
        if self.fail_at == len(self.calls):
            raise RuntimeError("do-not-persist-test-secret")
        if self.wrong_identity:
            return [SimpleNamespace(rail_operator_code="OTHER", line_code="03", station_code="0312", day_code=params["day_code"])]
        return []


@pytest.mark.asyncio
async def test_explicit_no_data_continues_other_stations_and_preserves_last_good_table(test_settings):
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 9})
    fake = FakeClient()
    async def get(**params):
        fake.calls.append(params)
        if params["station_code"] == "0312":
            raise KricNoDataError("KRIC returned no data (03)")
        return []
    fake.get_station_timetable = get
    fake.get_subway_timetable = get
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(), code("0313", "다른역")), None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        stations = await service._sync_codes(session, (code(), code("0313", "다른역")))
        old_time = datetime.now(UTC) - timedelta(days=9)
        session.add(KricTimetableSnapshot(station_id=stations[0].id, day_code="8", collected_at=old_time,
            items_json=[{"departure_time": "090000", "train_number": "old"}]))
        await session.commit()
        result = await service.collect(session)
        assert result["status"] == "success"
        assert result["no_data_snapshot_count"] == 3
        assert result["stored_snapshot_count"] == 3
        assert result["attempted_snapshot_count"] == 6
        assert result["provider_call_count"] == 9
        assert result["failed_snapshot_count"] == 0
        table = await stored_rail_timetables(session, [], "8", station_codes=[stations[0]])
        assert table.items[0].collection_status == "no_data"
        assert table.items[0].last_attempt_at is not None
        assert table.items[0].items[0].train_number == "old"
        assert table.items[0].stale
        assert table.items[0].next_departure is None
        attempts = (await session.scalars(select(KricTimetableAttempt))).all()
        assert sorted(row.outcome for row in attempts) == ["no_data"] * 3 + ["stored"] * 3
    await engine.dispose()


@pytest.mark.asyncio
async def test_real_sdk_header_only_no_data_does_not_stop_the_batch(test_settings):
    """2026-12-03부터 KRIC 자료 없음은 body 없이 header만 온다. 실제 SDK를 거쳐도 실패가 아닌 자료 없음이다."""
    import httpx
    from kric import KricClient

    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake",
                                                "kric_timetable_max_calls": 12})
    requests: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"header": {"resultCnt": 0, "resultCode": "03", "resultMsg": "데이터가 없습니다."}})

    def factory(key, **kwargs):
        return KricClient(key, client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))

    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(), code("0313", "다른역")), None)),
        client_factory=factory, sleep=AsyncMock())
    async with session_factory() as session:
        result = await service.collect(session)
        assert result["status"] == "success"
        assert result["failed_snapshot_count"] == 0
        assert result["no_data_snapshot_count"] == 6
        assert set(requests) == {"stationTimetable", "subwayTimetable"}
        attempts = (await session.scalars(select(KricTimetableAttempt))).all()
        assert [row.outcome for row in attempts] == ["no_data"] * 6
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [1, 2])
async def test_alternate_timetable_fills_missing_station_with_actual_typed_times_within_budget(test_settings, budget):
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": budget})
    fake = FakeClient()
    async def primary(**params):
        fake.calls.append(params)
        raise KricNoDataError("03")
    async def alternate(**params):
        fake.calls.append(params)
        return [SimpleNamespace(rail_operator_code=params["rail_operator_code"], line_code=params["line_code"],
            station_code=params["station_code"], day_code=params["day_code"], arrival_time=None,
            departure_time="091500", train_number="actual")]
    fake.get_station_timetable, fake.get_subway_timetable = primary, alternate
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    sleep = AsyncMock()
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(),), None)), client_factory=lambda *a, **kw: fake, sleep=sleep)
    async with factory() as session:
        result = await service.collect(session)
        assert result["provider_call_count"] == budget and len(fake.calls) == budget
        assert result["stored_snapshot_count"] == result["alternate_stored_snapshot_count"] == budget - 1
        assert result["no_data_snapshot_count"] == result["alternate_deferred_snapshot_count"] == 2 - budget
        snapshot = await session.scalar(select(KricTimetableSnapshot))
        if budget == 2:
            assert snapshot.items_json[0]["departure_time"] == "091500"
            assert snapshot.items_json[0]["terminal_station_code"] is None
            assert snapshot.items_json[0]["provider_operation"] == "trainUseInfo/subwayTimetable"
            sleep.assert_awaited_once_with(5)
        else:
            assert snapshot is None
            sleep.assert_not_awaited()
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("errors,expected_status,expected_calls,stored", [
    ({2: KricServerError("private-provider-message")}, "partial", 3, 2),
    ({1: KricServerError("a"), 2: KricServerError("b"), 3: KricServerError("c")}, "failed", 3, 0),
])
async def test_station_server_failure_is_isolated_and_three_consecutive_failures_stop_batch(test_settings, errors, expected_status, expected_calls, stored):
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 6})
    fake = FakeClient()
    original = fake.get_station_timetable
    async def get(**params):
        if len(fake.calls) + 1 in errors:
            fake.calls.append(params)
            raise errors[len(fake.calls)]
        return await original(**params)
    fake.get_station_timetable = get
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(),), None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        result = await service.collect(session)
        assert result["status"] == expected_status
        assert result["attempted_snapshot_count"] == expected_calls
        assert result["stored_snapshot_count"] == stored
        assert await session.scalar(select(func.count()).select_from(KricTimetableSnapshot)) == stored
        run = await session.scalar(select(CollectionRun).where(CollectionRun.trigger == TRIGGER))
        assert "private-provider" not in (run.error_message or "")
        assert (await service.collect(session))["status"] == "skipped"
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [KricAuthError("secret"), KricRateLimitError("secret")])
async def test_station_auth_and_quota_errors_stop_without_trying_another_station(test_settings, failure):
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake"})
    fake = FakeClient()
    async def get(**params):
        fake.calls.append(params)
        raise failure
    fake.get_station_timetable = get
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(),), None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        with pytest.raises(RuntimeError):
            await service.collect(session)
        assert len(fake.calls) == 1
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("run_status", ["success", "failed", "running"])
async def test_hourly_batch_guard_includes_failed_and_abandoned_runs(test_settings, monkeypatch, run_status):
    now = datetime(2026, 9, 27, 3, 59, tzinfo=UTC)
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: now)
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake"})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    fetch = AsyncMock(return_value=((code(),), None))
    async with factory() as session:
        session.add(CollectionRun(trigger=TRIGGER, started_at=now - timedelta(minutes=59), status=run_status))
        await session.commit()
        result = await KricTimetableCollectionService(settings, code_fetcher=fetch).collect(session)
    assert result["status"] == "skipped"
    fetch.assert_not_awaited()
    await engine.dispose()


@pytest.mark.asyncio
async def test_budget_empty_success_mapping_and_no_request_on_second_run(test_settings):
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 2})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    fake, sleep = FakeClient(), AsyncMock()
    fetch = AsyncMock(return_value=((code(), code("0313", "다른역")), None))
    service = KricTimetableCollectionService(settings, code_fetcher=fetch, client_factory=lambda *a, **kw: fake, sleep=sleep)
    async with factory() as session:
        session.add_all([place(datetime.now(UTC)), place(datetime.now(UTC), "다른역", "다른기관")])
        await session.commit()
        result = await service.collect(session)
        assert result["stored_snapshot_count"] == 2
        assert result["deferred_snapshot_count"] == 4
        assert result["linked_station_count"] == 1
        assert await session.scalar(select(func.count()).select_from(KricTimetableSnapshot)) == 2
        assert all(row.items_json == [] for row in (await session.scalars(select(KricTimetableSnapshot))).all())
        assert (await service.collect(session))["status"] == "skipped"
    assert len(fake.calls) == 2
    sleep.assert_awaited_once_with(5)
    fetch.assert_awaited_once()
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong_identity", [False, True])
async def test_failure_keeps_previous_success_and_blocks_retry(test_settings, wrong_identity):
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 3})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    fake = FakeClient()
    fake.fail_at = 2
    fake.wrong_identity = wrong_identity
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(),), None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        with pytest.raises(RuntimeError) as raised:
            await service.collect(session)
        import traceback
        assert "do-not-persist-test-secret" not in "".join(traceback.format_exception(raised.value))
        assert await session.scalar(select(func.count()).select_from(KricTimetableSnapshot)) == (0 if wrong_identity else 1)
        run = await session.scalar(select(CollectionRun).where(CollectionRun.trigger == TRIGGER))
        assert run.status == "failed"
        assert "secret" not in run.error_message
        assert (await service.collect(session))["status"] == "skipped"
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [(), (code(), code()), (code(station=""),)])
async def test_bad_code_file_cannot_clear_existing_mapping(test_settings, rows):
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    await init_database(engine)
    async with factory() as session:
        service = KricTimetableCollectionService(test_settings)
        await service._sync_codes(session, (code(),))
        await session.commit()
        with pytest.raises(ValueError):
            await service._sync_codes(session, rows)
        assert (await session.scalar(select(KricStationCode))).active
    await engine.dispose()


@pytest.mark.asyncio
async def test_station_sync_persists_full_json_catalog_and_reapplies_manual_mapping(test_settings):
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    await init_database(engine)
    now = datetime.now(UTC)
    codes = (code("001", "서울역"), code("002", "새역", line="02"))
    async with factory() as session:
        exact = place(now, "서울역")
        manual_target = RailStationReference(source="kric_public_file", identity_key="manual/새역", rail_operator_name="다른운영사",
            operating_line_name="지선", station_number="999", station_name="환승역", first_seen_at=now, last_seen_at=now)
        session.add_all([exact, manual_target])
        await session.flush()
        service = KricTimetableCollectionService(test_settings)
        await service._sync_codes(session, codes)
        registry = await session.get(KricStationMappingRegistry, 1)
        assert registry is not None
        catalog_by_station = {row["station_code"]: row for row in registry.catalog_json}
        assert catalog_by_station["001"]["station_name"] == "서울역"
        assert catalog_by_station["002"]["station_name"] == "새역"
        assert {row["operator_code"] for row in registry.catalog_json} == {"S1"}
        assert {row["station_code"] for row in registry.automatic_mappings_json} == {"001"}
        registry.manual_mappings_json = [{"operator_code": "S1", "line_code": "02", "station_code": "002",
            "rail_station_identity_key": manual_target.identity_key, "note": "기관 자료 확인"}]
        await session.commit()

        rows = await service._sync_codes(session, codes)
        await session.commit()
        assert rows[0].rail_station_id == exact.id
        assert rows[1].rail_station_id == manual_target.id
        refreshed = await session.get(KricStationMappingRegistry, 1)
        assert refreshed is not None and refreshed.manual_mappings_json[0]["station_code"] == "002"
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("period,status,source,hour,stale,expected", [
    (None, "success", "kasi_holiday_info", 3, False, "calendar"),
    ("8", "success", "kasi_holiday_info", 3, False, "selected_period"),
    (None, "sample", "sample_holiday_info", 3, False, "calendar_unavailable"),
    (None, "upstream_error", "kasi_holiday_info", 3, False, "calendar_unavailable"),
    (None, "success", "kasi_holiday_info", 17, False, "overnight_unresolved"),
    (None, "success", "kasi_holiday_info", 3, True, "calendar"),
])
async def test_read_models_avoid_invented_next_train(test_settings, monkeypatch, period, status, source, hour, stale, expected):
    now = datetime(2026, 9, 27, hour, tzinfo=UTC)
    monkeypatch.setattr("app.services.rail_timetable.now_utc", lambda: now)
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    await init_database(engine)
    async with factory() as session:
        if status == "success" and source == "kasi_holiday_info":
            session.add(RailServiceDay(service_date=(now + timedelta(hours=9)).date(), day_code="9", verified_at=now))
        target = place(now)
        session.add(target)
        await session.flush()
        station = KricStationCode(operator_code="S1", line_code="03", station_code="0312", operator_name="운영기관", line_name="3호선", station_name="테스트역", rail_station_id=target.id, active=True, last_seen_at=now)
        session.add(station)
        await session.flush()
        session.add(KricTimetableSnapshot(station_id=station.id, day_code=period or "9", collected_at=now - (timedelta(days=8, seconds=1) if stale else timedelta(days=7, hours=23)), items_json=[
            {"departure_time": "000030", "train_number": "0001"},
            {"departure_time": "235960", "train_number": "bad"},
            {"departure_time": "140030", "train_number": "0012"},
        ]))
        await session.commit()
        result = await stored_rail_timetables(session, [target], period)
        assert result.basis == expected
        if expected in {"calendar_unavailable", "overnight_unresolved"}:
            assert result.items[0].status == "day_unresolved"
        next_train = result.items[0].next_departure
        if expected == "calendar" and not stale:
            assert next_train.train_number == "0012"
        else:
            assert next_train is None
        if period or expected == "calendar":
            assert result.items[0].items[0].departure_time == "000030"
            assert result.items[0].stale == stale
        summary = await stored_rail_timetables(session, [target], period, summary_only=True)
        assert summary.items[0].items == []
        assert summary.items[0].next_departure == result.items[0].next_departure
        assert summary.items[0].departure_count == result.items[0].departure_count
    await engine.dispose()


def test_rail_api_input_boundaries_and_missing_place(client):
    for ids in ["", "-1", "0", "a", "1,2,3,4,5,6", "١", "2147483648", "999999999999999999999999"]:
        assert client.get("/v1/transport/rail/timetables", params={"place_ids": ids}).status_code == 422
    assert client.get("/v1/transport/rail/timetables", params={"place_ids": "999999"}).status_code == 404
    assert client.get("/v1/transport/rail/timetables", params={"place_ids": "2147483647"}).status_code == 404
    assert client.get("/v1/transport/rail/timetables", params={"place_ids": "1", "day_code": "0"}).status_code == 422


def test_rail_marker_api_batch_boundaries(client):
    for ids in ["", "-1", "0", "a", "1,", "١", "2147483648", ",".join(["1"] * 301)]:
        assert client.get("/v1/transport/rail/departures", params={"place_ids": ids}).status_code == 422
    assert client.get("/v1/transport/rail/departures", params={"place_ids": "999999"}).status_code == 404
    assert client.get("/v1/transport/rail/departures", params={"place_ids": ",".join(["1"] * 300)}).status_code == 404


def test_rail_marker_api_strips_full_timetable_and_deduplicates(client, monkeypatch):
    from contextlib import asynccontextmanager
    from app.schemas import RailDepartureSummaryResponse, RailTimetableResponse, RailTimetableItem, RailDepartureItem
    now = datetime(2026, 9, 28, 3, tzinfo=UTC)
    target = place(now)
    target.id = 1
    class Session:
        async def scalars(self, statement):
            return SimpleNamespace(all=lambda: [target])
    @asynccontextmanager
    async def db():
        yield Session()
    monkeypatch.setattr(client.app.state, "session_factory", db)
    departure = RailDepartureItem(departure_time="140000")
    lookup = AsyncMock(return_value=RailTimetableResponse(generated_at=now, basis="calendar", day_code="8", items=[
        RailTimetableItem(place_id=1, station_name="역", status="stored", next_departure=departure, departure_count=2, items=[departure, departure]),
    ]))
    monkeypatch.setattr("app.main.stored_rail_timetables", lookup)
    response = client.get("/v1/transport/rail/departures", params={"place_ids": "1,1"})
    assert response.status_code == 200
    body = response.json()
    assert "items" not in body["items"][0]
    assert body["items"][0]["departure_count"] == 2
    assert body["items"][0]["next_departure"]["departure_time"] == "140000"
    RailDepartureSummaryResponse.model_validate(body)
    assert lookup.await_args.kwargs == {"summary_only": True, "allow_holiday_fallback": False}
    assert len(lookup.await_args.args[1]) == 1


def test_rail_marker_api_300_distinct_stations_uses_five_reads(client, monkeypatch):
    import asyncio
    from sqlalchemy import event

    now = datetime(2026, 9, 28, 3, tzinfo=UTC)
    monkeypatch.setattr("app.services.rail_timetable.now_utc", lambda: now)

    async def seed():
        async with client.app.state.session_factory() as session:
            targets = [place(now, f"대량검증역{i}") for i in range(300)]
            session.add_all(targets)
            await session.flush()
            codes = [KricStationCode(operator_code="S1", line_code="03", station_code=f"{i:04d}",
                operator_name="운영기관", line_name="3호선", station_name=target.station_name,
                rail_station_id=target.id, active=True, last_seen_at=now) for i, target in enumerate(targets)]
            session.add_all(codes)
            session.add(RailServiceDay(service_date=now.date(), day_code="8", verified_at=now))
            await session.flush()
            for i, station in enumerate(codes):
                session.add(KricTimetableSnapshot(station_id=station.id, day_code="8", collected_at=now,
                    items_json=[{"departure_time": "140000", "train_number": f"{j:04d}",
                        "terminal_station_code": f"{(i + 1) % 300:04d}"} for j in range(344)]))
            await session.commit()
            return [target.id for target in targets]

    ids = asyncio.run(seed())
    reads = []
    def count_reads(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith("SELECT"):
            reads.append(statement)
    event.listen(client.app.state.engine.sync_engine, "before_cursor_execute", count_reads)
    try:
        response = client.get("/v1/transport/rail/departures", params={"place_ids": ",".join(map(str, ids))})
    finally:
        event.remove(client.app.state.engine.sync_engine, "before_cursor_execute", count_reads)
    assert response.status_code == 200
    items = {row["place_id"]: row for row in response.json()["items"]}
    assert len(items) == 300
    assert len(reads) == 5  # 장소·달력·코드·스냅샷·최근 수집 결과 각각 한 번, 역별 조회 없음
    assert len(response.content) < 200_000
    for i, place_id in enumerate(ids):
        item = items[place_id]
        assert item["status"] == "stored"
        assert item["departure_count"] == 344
        assert "items" not in item
        assert item["next_departure"]["destination_name"] == f"대량검증역{(i + 1) % 300}"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,source", [("success", "kasi_holiday_info"), ("sample", "sample_holiday_info"), ("upstream_error", "kasi_holiday_info")])
async def test_verified_calendar_only_and_preservation(test_settings, monkeypatch, status, source):
    now = datetime(2026, 9, 28, 3, tzinfo=UTC)  # 월요일을 공휴일 표본으로 지정한다.
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: now)
    response = SimpleNamespace(status=status, source=source, items=[SimpleNamespace(local_date=now.date(), is_holiday=True)])
    lookup = AsyncMock(return_value=response)
    monkeypatch.setattr("app.services.kric_collection.HolidayService.get_holidays", lookup)
    settings = test_settings.model_copy(update={"data_go_kr_service_key": "fake"})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    old = now - timedelta(days=3)
    async with factory() as session:
        session.add(RailServiceDay(service_date=now.date(), day_code="9", verified_at=old))
        await session.commit()
        await KricTimetableCollectionService(settings)._sync_calendar(session)
        await session.commit()
        rows = (await session.scalars(select(RailServiceDay).order_by(RailServiceDay.service_date))).all()
        assert rows[0].day_code == "9"
        if status == "success":
            assert len(rows) == 32
            assert rows[1].day_code == "8"
            assert rows[5].day_code == "7"
            assert rows[6].day_code == "9"
        else:
            assert len(rows) == 1
            assert rows[0].verified_at.replace(tzinfo=UTC) == old
    await engine.dispose()


@pytest.mark.asyncio
async def test_daily_refresh_allows_one_batch_and_ambiguous_names_stay_unlinked(test_settings, monkeypatch):
    now = datetime(2026, 9, 27, 3, tzinfo=UTC)
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: now)
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 1})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    fake = FakeClient()
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(), code("different")), None)), client_factory=lambda *a, **kw: fake)
    async with factory() as session:
        session.add_all([place(now), CollectionRun(trigger=TRIGGER, started_at=now - timedelta(hours=48), status="failed")])
        await session.commit()
        result = await service.collect(session)
        assert result["status"] == "success"
        assert result["linked_station_count"] == 0
        assert len(fake.calls) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_lease_survives_commits_and_releases(test_settings):
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    if engine.dialect.name != "postgresql":
        await engine.dispose()
        pytest.skip("PostgreSQL advisory lock 통합 검증")
    service = KricTimetableCollectionService(test_settings)
    async with factory() as first, factory() as second:
        async with kric_lease(first) as acquired:
            assert acquired
            await first.commit()
            async with kric_lease(second) as other:
                assert not other
        async with kric_lease(second) as released:
            assert released
    await engine.dispose()


@pytest.mark.asyncio
async def test_incomplete_calendar_cannot_overwrite_saved_holiday(test_settings, monkeypatch):
    from kasi._http import KasiHttpResult
    now = datetime(2026, 9, 28, 3, tzinfo=UTC)
    old = now - timedelta(days=3)
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: now)
    # dateName이 빈 행: 실제 kasi holiday_month()가 KasiParseError로 그 달 전체를 거부해야 한다.
    row = {"dateKind": "01", "dateName": "", "isHoliday": "Y", "locdate": "20260928", "seq": 1}
    monkeypatch.setattr("kasi._http.KasiHttp.get_result", AsyncMock(return_value=KasiHttpResult(
        body={"items": {"item": row}, "pageNo": 1, "numOfRows": 50, "totalCount": 1},
        request={}, response={"status_code": 200},
    )))
    settings = test_settings.model_copy(update={"data_go_kr_service_key": "fake"})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    async with factory() as session:
        session.add(RailServiceDay(service_date=now.date(), day_code="9", verified_at=old))
        await session.commit()
        await KricTimetableCollectionService(settings)._sync_calendar(session)
        await session.commit()
        saved = await session.get(RailServiceDay, now.date())
        assert saved.day_code == "9"
        assert saved.verified_at.replace(tzinfo=UTC) == old
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("count,items", [
    (None, []), ("bad", []), (0.0, []), (False, []),
    (0, [{"locdate": "20260928", "dateName": "휴일", "isHoliday": "Y"}]),
])
async def test_actual_kasi_parser_cannot_turn_unverified_month_into_weekday(
    test_settings, monkeypatch, count, items,
):
    from kasi._http import KasiHttpResult
    now = datetime(2026, 9, 28, 3, tzinfo=UTC)
    old = now - timedelta(days=3)
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: now)
    body = {"items": {"item": items}, "pageNo": 1, "numOfRows": 50}
    if count is not None:
        body["totalCount"] = count
    # Page를 가짜로 만들지 않고 고정 provider의 _get_page/모델 변환을 그대로 통과한다.
    monkeypatch.setattr("kasi._http.KasiHttp.get_result", AsyncMock(return_value=KasiHttpResult(
        body=body, request={}, response={"status_code": 200},
    )))
    settings = test_settings.model_copy(update={"data_go_kr_service_key": "fake"})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    async with factory() as session:
        session.add(RailServiceDay(service_date=now.date(), day_code="9", verified_at=old))
        await session.commit()
        await KricTimetableCollectionService(settings)._sync_calendar(session)
        await session.commit()
        saved = await session.get(RailServiceDay, now.date())
        assert saved.day_code == "9"
        assert saved.verified_at.replace(tzinfo=UTC) == old
    await engine.dispose()


@pytest.mark.asyncio
async def test_wait_cannot_start_request_after_batch_deadline(test_settings, monkeypatch):
    start = datetime(2026, 9, 27, 3, tzinfo=UTC)
    clock = [start]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake"})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    fake = FakeClient()
    original = fake.get_station_timetable
    async def fetch(**params):
        result = await original(**params)
        clock[0] = start + timedelta(hours=3, seconds=-1)
        return result
    async def sleep(seconds):
        clock[0] += timedelta(seconds=seconds)
    fake.get_station_timetable = fetch
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(),), None)), client_factory=lambda *a, **kw: fake, sleep=sleep)
    async with factory() as session:
        result = await service.collect(session)
        assert result["stored_snapshot_count"] == 1
        assert len(fake.calls) == 1
    await engine.dispose()


def test_provider_coverage_counts_active_codes_and_freshness(client):
    import asyncio
    async def seed():
        now = datetime.now(UTC)
        async with client.app.state.session_factory() as session:
            target = place(now)
            session.add(target)
            await session.flush()
            for index in range(3):
                station = KricStationCode(operator_code="S1", line_code="03", station_code=str(index), operator_name="운영기관", line_name="3호선", station_name=f"역{index}", rail_station_id=target.id if index == 0 else None, active=index < 2, last_seen_at=now)
                session.add(station)
                await session.flush()
                session.add(KricTimetableSnapshot(station_id=station.id, day_code="9", collected_at=now - (timedelta(days=8, hours=1) if index == 1 else timedelta(days=7, hours=23)), items_json=[]))
            await session.commit()
    asyncio.run(seed())
    coverage = client.get("/v1/transport/providers").json()["kric_coverage"]
    assert coverage["station_count"] == 2
    assert coverage["linked_station_count"] == 1
    assert coverage["expected_snapshots"] == 6
    assert coverage["stored_snapshots"] == 2
    assert coverage["fresh_snapshots"] == 1
    assert coverage["oldest_collected_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("age,status", [(0.5, "throttled"), (2, "not_collected")])
async def test_skipped_kric_guard_is_visible_without_claiming_collection(test_settings, monkeypatch, age, status):
    from app.services.provider_status import provider_status
    now = datetime(2026, 9, 27, 4, 40, tzinfo=UTC)
    monkeypatch.setattr("app.services.provider_status.now_utc", lambda: now)
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake"})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    async with factory() as session:
        session.add(CollectionRun(started_at=now - timedelta(hours=age), finished_at=now, trigger=TRIGGER, status="skipped"))
        await session.commit()
        response = await provider_status(session, settings)
        item = next(item for item in response.items if item.source == "kric_timetable")
        assert item.status == status
        assert item.last_success_at is None
        assert item.last_started_at is None
        assert item.next_due_at == ((now - timedelta(hours=age)).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
        assert item.error_code is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_confirmed_no_data_waits_for_the_weekly_slot_but_budget_deferred_one_returns_next_day(test_settings, monkeypatch):
    # 저장본이 없는 역·요일이 두 조회 모두 03이면 노선의 차례까지 다시 묻지 않는다. 예산 때문에 대체 조회를
    # 못 한 역은 확정이 아니므로 다음 날 다시 묻는다(시간당 예산을 저장본 갱신에 돌려준다).
    clock = [datetime(2026, 12, 11, 1, 0, tzinfo=UTC)]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 5})
    fake = FakeClient()
    async def no_data(**params):
        fake.calls.append(params)
        raise KricNoDataError("03")
    fake.get_station_timetable = fake.get_subway_timetable = no_data
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(),), None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        await service.collect(session)  # 5회: 두 요일 확정(4회) + 마지막 요일은 1차 조회만 하고 예산 소진
        outcomes = {row.day_code: row.outcome for row in (await session.scalars(select(KricTimetableAttempt))).all()}
        assert sorted(outcomes.values()) == ["no_data", "no_data", "pending"]
        deferred_day = next(day for day, value in outcomes.items() if value == "pending")
        clock[0] += timedelta(hours=25)
        fake.calls.clear()
        await service.collect(session)
        assert {row["day_code"] for row in fake.calls} == {deferred_day}
        # 노선이 하나뿐이라 차례는 월요일 0시(KST)다. 그 직전에는 쉬고, 차례에 한 번만 묻고, 다음 날에는 다시 쉰다.
        for now, days in ((datetime(2026, 12, 13, 14, tzinfo=UTC), set()), (datetime(2026, 12, 13, 15, tzinfo=UTC), {"7", "8", "9"}),
                          (datetime(2026, 12, 14, 15, tzinfo=UTC), set())):
            clock[0] = now
            fake.calls.clear()
            service.settings = settings.model_copy(update={"kric_timetable_max_calls": 20})
            await service.collect(session)
            assert {row["day_code"] for row in fake.calls} == days
    await engine.dispose()


@pytest.mark.asyncio
async def test_no_data_for_station_with_previous_table_is_retried_next_day(test_settings, monkeypatch):
    # 예전 저장본이 있는 역의 03은 일시적일 수 있으므로 보류하지 않고 다음 날 다시 묻는다.
    clock = [datetime(2026, 12, 11, 1, 0, tzinfo=UTC)]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 20})
    fake = FakeClient()
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(),), None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        await service.collect(session)  # 빈 성공 응답도 저장본이다.
        assert await session.scalar(select(func.count()).select_from(KricTimetableSnapshot)) == 3
        async def no_data(**params):
            fake.calls.append(params)
            raise KricNoDataError("03")
        fake.get_station_timetable = fake.get_subway_timetable = no_data
        clock[0] += timedelta(days=7)
        await service.collect(session)
        assert [row.outcome for row in (await session.scalars(select(KricTimetableAttempt))).all()] == ["no_data"] * 3
        clock[0] += timedelta(hours=25)
        fake.calls.clear()
        await service.collect(session)
        assert {row["day_code"] for row in fake.calls} == {"7", "8", "9"}
    await engine.dispose()


@pytest.mark.asyncio
async def test_week_old_no_data_recheck_waits_behind_expired_stored_tables(test_settings, monkeypatch):
    # 차례가 된 "데이터 없음" 역은 저장본이 없어도 만료된 저장본 갱신보다 먼저 예산을 쓰지 않는다.
    clock = [datetime(2026, 12, 11, 1, 0, tzinfo=UTC)]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 20})
    fake = FakeClient()
    async def timetable(**params):
        fake.calls.append(params)
        if params["station_code"] == "0313":
            raise KricNoDataError("03")
        return []
    fake.get_station_timetable = fake.get_subway_timetable = timetable
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(), code("0313", "빈역")), None)),
        client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        await service.collect(session)
        assert await session.scalar(select(func.count()).select_from(KricTimetableSnapshot)) == 3
        clock[0] += timedelta(days=8)
        fake.calls.clear()
        service.settings = settings.model_copy(update={"kric_timetable_max_calls": 3})
        await service.collect(session)
        assert [row["station_code"] for row in fake.calls] == ["0312"] * 3
    await engine.dispose()


def test_weekly_slots_keep_a_line_together_and_spread_lines_over_the_week():
    # 운영과 비슷한 크기: 노선 46개, 역 1,108개(가장 긴 노선 80역).
    sizes = [80, 60, 60, 50, 50, 40, 40, 40] + [688 // 38] * 37 + [688 - 37 * (688 // 38)]
    stations = [KricStationCode(id=line * 1000 + index, operator_code="S1", line_code=f"L{line:02}", station_code=str(index))
                for line, size in enumerate(sizes) for index in range(size)]
    slots = refresh_slots(reversed(stations))
    assert slots == refresh_slots(stations) and set(slots) == {row.id for row in stations}
    assert all(len({slots[row.id] for row in stations if row.line_code == line}) == 1 for line in {row.line_code for row in stations})
    per_day = Counter(slot // 24 for slot in slots.values())
    assert set(per_day) == set(range(7)) and max(per_day.values()) <= 1.5 * len(stations) / 7
    assert refresh_slots([]) == {}


@pytest.mark.parametrize("now,slot,expected", [
    (datetime(2026, 12, 21, 0, 0, tzinfo=SEOUL_TZ), 0, datetime(2026, 12, 21, tzinfo=SEOUL_TZ)),
    (datetime(2026, 12, 20, 23, 59, tzinfo=SEOUL_TZ), 0, datetime(2026, 12, 14, tzinfo=SEOUL_TZ)),
    (datetime(2026, 12, 23, 14, 0, tzinfo=SEOUL_TZ), 62, datetime(2026, 12, 23, 14, tzinfo=SEOUL_TZ)),
    (datetime(2026, 12, 23, 13, 0, tzinfo=SEOUL_TZ), 62, datetime(2026, 12, 16, 14, tzinfo=SEOUL_TZ)),
    (datetime(2027, 1, 1, 9, 0, tzinfo=SEOUL_TZ), 167, datetime(2026, 12, 27, 23, tzinfo=SEOUL_TZ)),
])
def test_slot_started_is_the_latest_turn_in_korean_time(now, slot, expected):
    assert slot_started(slot, now.astimezone(UTC)) == expected


@pytest.mark.asyncio
async def test_weekly_deadline_is_per_station_and_day_even_before_the_next_slot(test_settings, monkeypatch):
    # 월요일 0시 차례보다 한 시간 일찍 받은 표다. 다음 차례 전에도 7일이 된 요일만 받는다.
    now = datetime(2027, 1, 3, 23, tzinfo=SEOUL_TZ).astimezone(UTC)
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: now)
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake"})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    client = FakeClient()
    service = KricTimetableCollectionService(settings, client_factory=lambda *a, **kw: client, sleep=AsyncMock(),
                                              code_fetcher=AsyncMock(return_value=((code(),), None)))
    try:
        async with factory() as session:
            station = KricStationCode(operator_code="S1", line_code="03", station_code="0312", operator_name="운영기관",
                                      line_name="3호선", station_name="테스트역", active=True, last_seen_at=now)
            session.add(station)
            await session.flush()
            for day, seconds in (("7", -1), ("8", 0), ("9", 1)):
                at = now - timedelta(days=7) + timedelta(seconds=seconds)
                session.add(KricTimetableSnapshot(station_id=station.id, day_code=day, collected_at=at, items_json=[]))
            await session.commit()
            await service.collect(session)
            assert Counter(call["day_code"] for call in client.calls) == {"7": 1, "8": 1}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_switching_to_weekly_refresh_spreads_calls_and_never_lets_a_table_expire(test_settings, monkeypatch):
    # 하루에 한 번 받던 저장본이 모두 새것인 상태에서 바꾼 뒤 3주를 돌린다. 노선 14개에 역이 하나씩이다.
    start = datetime(2026, 12, 23, 13, tzinfo=UTC)
    clock = [start]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake"})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    fake = FakeClient()
    codes = tuple(code("0312", f"역{index}", f"{index:02}") for index in range(14))
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=(codes, None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        for index in range(14):
            station = KricStationCode(operator_code="S1", line_code=f"{index:02}", station_code="0312", operator_name="운영기관",
                                      line_name="3호선", station_name=f"역{index}", active=True, last_seen_at=start)
            session.add(station)
            await session.flush()
            for day in ("7", "8", "9"):
                at = start - timedelta(hours=(index * 5) % 24)
                session.add_all([KricTimetableSnapshot(station_id=station.id, day_code=day, collected_at=at, items_json=[]),
                                 KricTimetableAttempt(station_id=station.id, day_code=day, attempted_at=at, outcome="stored", provider="kric")])
        await session.commit()
        per_day, times = Counter(), defaultdict(list)
        while clock[0] < start + timedelta(days=21):
            oldest = await session.scalar(select(func.min(KricTimetableSnapshot.collected_at)))
            assert clock[0] - (oldest if oldest.tzinfo else oldest.replace(tzinfo=UTC)) <= timedelta(days=7, hours=6)
            fake.calls.clear()
            await service.collect(session)
            per_day[(clock[0] - start).days] += len(fake.calls)
            for row in fake.calls:
                times[(row["line_code"], row["day_code"])].append(clock[0])
            clock[0] += timedelta(hours=6)
    await engine.dispose()
    # 바꾼 첫 주에도 하루 평균(6회)의 두 배를 넘지 않는다. 그 뒤로는 날마다 6회 안팎(한 노선은 3회)이고, 같은 요일에 몰리지 않은 채
    # 정확히 7일마다 받는다. 차례 직전에 받은 노선은 차례보다 조금 이른 그 시각을 계속 지키므로 하루 경계에서 한 노선이 앞뒤 날로 갈릴 수 있다.
    assert len(times) == 42 and max(per_day.values()) <= 12
    assert all(3 <= per_day[day] <= 9 for day in range(7, 21))
    assert [sum(per_day[day] for day in range(week, week + 7)) for week in (7, 14)] == [42, 42]
    settled = [[at for at in row if at >= start + timedelta(days=7)] for row in times.values()]
    assert all(len(row) == 2 and row[1] - row[0] == timedelta(days=7) for row in settled)


@pytest.mark.asyncio
async def test_failed_refresh_is_retried_after_half_a_day_and_keeps_the_table(test_settings, monkeypatch):
    clock = [datetime(2026, 12, 11, 1, 0, tzinfo=UTC)]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 20})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    fake = FakeClient()
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(),), None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    async with factory() as session:
        await service.collect(session)
        async def broken(**params):
            fake.calls.append(params)
            if params["day_code"] == "8":
                raise KricServerError("bad")
            return []
        fake.get_station_timetable = broken
        clock[0] = datetime(2026, 12, 13, 15, 0, tzinfo=UTC)  # 월요일 0시(KST), 이 노선의 차례
        for hours, days in ((0, ["7", "8", "9"]), (11, []), (12, ["8"])):
            clock[0] = datetime(2026, 12, 13, 15, 0, tzinfo=UTC) + timedelta(hours=hours)
            fake.calls.clear()
            await service.collect(session)
            assert sorted(row["day_code"] for row in fake.calls) == days
        assert await session.scalar(select(func.count()).select_from(KricTimetableSnapshot)) == 3
    await engine.dispose()


@pytest.mark.asyncio
async def test_new_tables_update_the_neighbors_of_their_own_line_only(test_settings, monkeypatch):
    clock = [datetime(2026, 12, 11, 1, 0, tzinfo=UTC)]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 20})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code(line="Z1"),), None)), client_factory=lambda *a, **kw: FakeClient(), sleep=AsyncMock())
    seen = []
    async def verified(session, area, line, stops):
        seen.append((area, line))
        return [{**stop, "next_verified": True} for stop in stops]
    monkeypatch.setattr("app.services.kric_route_verification.verified_stops", verified)
    async with factory() as session:
        for line, collected in (("Z1", clock[0]), ("Z2", clock[0])):
            session.add(KricRouteSnapshot(area_code="01", line_code=line, attempted_at=clock[0], outcome="stored", collected_at=collected,
                                          stops_json=[{"sequence": 1, "next_verified": False}]))
        await session.commit()
        assert (await service.collect(session))["verified_neighbor_count"] == 1 and seen == [("01", "Z1")]
        saved = {row.line_code: row.stops_json[0]["next_verified"] for row in (await session.scalars(select(KricRouteSnapshot))).all()}
        assert saved == {"Z1": True, "Z2": False}
        # 받은 시간표가 없는 시각에는 다시 확인하지 않는다.
        clock[0] += timedelta(hours=1)
        assert "verified_neighbor_count" not in await service.collect(session) and len(seen) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_failed_neighbor_check_keeps_the_run_successful_and_is_repeated_next_hour(test_settings, monkeypatch):
    clock = [datetime(2026, 12, 11, 1, 0, tzinfo=UTC)]
    monkeypatch.setattr("app.services.kric_collection.now_utc", lambda: clock[0])
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": "fake", "kric_timetable_max_calls": 20})
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    codes = (code(line="Z1"), code(line="Z2"))
    fake = FakeClient()
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=(codes, None)), client_factory=lambda *a, **kw: fake, sleep=AsyncMock())
    broken = {"Z1"}
    async def verified(session, area, line, stops):
        if line in broken:
            raise ValueError("시간표 형식")
        return [{**stop, "next_verified": True} for stop in stops]
    monkeypatch.setattr("app.services.kric_route_verification.verified_stops", verified)
    async with factory() as session:
        session.add_all([KricRouteSnapshot(area_code="01", line_code=line, attempted_at=clock[0], outcome="stored", collected_at=clock[0],
                                           stops_json=[{"sequence": 1, "next_verified": False}]) for line in ("Z1", "Z2")])
        await session.commit()
        async def neighbors():
            return {row.line_code: row.stops_json[0]["next_verified"] for row in (await session.scalars(select(KricRouteSnapshot))).all()}
        for hour, unverified in ((0, ["01:Z1"]), (1, ["01:Z1"]), (2, None), (3, None)):
            clock[0] = datetime(2026, 12, 11, 1 + hour, 0, tzinfo=UTC)
            if hour == 2:
                broken.clear()
            fake.calls.clear()
            result = await service.collect(session)
            # 시간표는 저장했고 실행도 성공이다. 다음 정각에는 KRIC을 다시 부르지 않고 확인만 이어서 한다.
            assert (result["status"], result.get("unverified_routes"), len(fake.calls)) == ("success", unverified, 0 if hour else 6)
            assert ("verified_neighbor_count" in result) is (hour < 3)
            assert await neighbors() == {"Z1": hour >= 2, "Z2": True}
    await engine.dispose()
