"""KRIC 노선 순서 수집: 대상 선정, 주기, 실패·빈 응답 때 마지막 정상본 보존."""
from collections import Counter
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from kric import KricClient
from sqlalchemy import select

from app.db.session import create_engine_and_session_factory, init_database
from app.models import CollectionRun, KricRouteSnapshot, KricStationCode, RawApiResponse
from app.services.kric_collection import kric_lease
from app.services.kric_route_collection import KricRouteCollectionService, metro_area

START = datetime(2026, 12, 22, 20, 50, tzinfo=UTC)
KEY = "route-secret-key"


def _row(area, line, sequence, station, name, operator="S1"):
    return {"mreaWideCd": area, "lnCd": line, "routCd": line, "routNm": f"{line}호선", "stinConsOrdr": sequence,
            "railOprIsttCd": operator, "stinCd": station, "stinNm": name}


def _ok(rows):
    return {"header": {"resultCnt": len(rows), "resultCode": "00", "resultMsg": "정상"}, "body": rows}


NO_DATA = {"header": {"resultCnt": 0, "resultCode": "03", "resultMsg": "데이터가 없습니다."}}
DENIED = {"header": {"resultCnt": 0, "resultCode": "30", "resultMsg": "등록되지 않은 서비스키입니다."}}


class World:
    def __init__(self, settings, monkeypatch):
        self.now, self.calls, self.answers = START, [], {}
        self.settings = settings.model_copy(update={"kric_timetable_collection_enabled": True, "kric_service_key": KEY})
        monkeypatch.setattr("app.services.kric_route_collection.now_utc", lambda: self.now)
        self.sleep = AsyncMock()

    def respond(self, request):
        key = (request.url.params["mreaWideCd"], request.url.params["lnCd"])
        self.calls.append(key)
        assert request.url.path.endswith("trainUseInfo/subwayRouteInfo")
        answer = self.answers.get(key, _ok([_row(*key, 1, "101", "가"), _row(*key, 2, "102", "나")]))
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    async def collect(self, session):
        self.calls = []
        client = lambda key, **_: KricClient(key, client=httpx.AsyncClient(transport=httpx.MockTransport(self.respond)))  # noqa: E731
        return await KricRouteCollectionService(self.settings, client_factory=client, sleep=self.sleep).collect(session)


@pytest.fixture
async def world(test_settings, monkeypatch):
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    await init_database(engine)
    async with factory() as session:
        for operator, line, station, active in (("S1", "2", "201", True), ("S1", "2", "202", True),
                                                ("KR", "K6", "K110", True), ("BS", "1", "119", True),
                                                ("DG", "3", "0312", False)):
            session.add(KricStationCode(operator_code=operator, line_code=line, station_code=station, operator_name="기관",
                                        line_name=line, station_name=station, active=active, last_seen_at=START))
        await session.commit()
        state = World(test_settings, monkeypatch)
        state.session, state.factory = session, factory
        yield state
    await engine.dispose()


async def _saved(session):
    return {(row.area_code, row.line_code): row for row in (await session.scalars(
        select(KricRouteSnapshot).execution_options(populate_existing=True))).all()}


def test_metro_area_follows_operator_and_korail_line():
    assert [metro_area(*key) for key in (("S1", "2"), ("KR", "1"), ("KR", "K6"), ("KR", "K7"), ("BG", "B1"),
                                         ("DG", "1"), ("GJ", "1"), ("DJ", "1"))] == [
        "01", "01", "02", "03", "02", "03", "04", "05"]


async def test_each_line_is_called_once_a_week(world):
    result = await world.collect(world.session)
    assert (result["status"], result["stored_route_count"], result["attempted_route_count"]) == ("success", 3, 3)
    # 운행하지 않는 역의 노선은 부르지 않고, 같은 노선의 두 역은 한 번만 부른다.
    assert Counter(world.calls) == Counter({("01", "2"): 1, ("02", "K6"): 1, ("02", "1"): 1})
    assert world.sleep.await_count == 2 and world.sleep.await_args.args == (5,)
    saved = await _saved(world.session)
    assert saved[("01", "2")].stops_json[1] == {
        "route_code": "2", "route_name": "2호선", "sequence": 2, "operator_code": "S1",
        "station_code": "102", "station_name": "나"}
    receipts = (await world.session.scalars(select(RawApiResponse))).all()
    assert {row.parse_status for row in receipts} == {"success"} and all(KEY not in (row.body_text or "") for row in receipts)

    world.now += timedelta(days=6, hours=23)
    assert (await world.collect(world.session))["status"] == "skipped" and world.calls == []
    world.now += timedelta(hours=1)
    assert (await world.collect(world.session))["stored_route_count"] == 3


async def test_failure_and_empty_answers_keep_the_last_good_route(world):
    await world.collect(world.session)
    before = {key: (row.collected_at, row.stops_json) for key, row in (await _saved(world.session)).items()}
    world.now += timedelta(days=7)
    world.answers = {("01", "2"): httpx.Response(500), ("02", "K6"): NO_DATA, ("02", "1"): _ok([])}
    result = await world.collect(world.session)
    assert (result["status"], result["failed_route_count"], result["no_data_route_count"]) == ("failed", 1, 2)
    saved = await _saved(world.session)
    assert {key: (row.collected_at, row.stops_json) for key, row in saved.items()} == before
    assert {key: row.outcome for key, row in saved.items()} == {
        ("01", "2"): "error", ("02", "K6"): "no_data", ("02", "1"): "no_data"}
    # 실패한 노선만 다음 날 다시 부른다.
    world.now += timedelta(hours=19)
    assert (await world.collect(world.session))["status"] == "skipped"
    world.now += timedelta(hours=1)
    world.answers = {}
    assert (await world.collect(world.session))["status"] == "success" and world.calls == [("01", "2")]


async def test_wrong_line_in_the_answer_is_not_stored(world):
    world.answers = {("01", "2"): _ok([_row("01", "3", 1, "301", "다")])}
    result = await world.collect(world.session)
    assert (result["status"], result["stored_route_count"], result["failed_route_count"]) == ("partial", 2, 1)
    row = (await _saved(world.session))[("01", "2")]
    assert (row.outcome, row.collected_at, row.stops_json) == ("error", None, None)


async def test_missing_approval_stops_after_one_call_and_waits(world):
    world.answers = dict.fromkeys([("01", "2"), ("02", "K6"), ("02", "1")], DENIED)
    with pytest.raises(RuntimeError, match="KricAuthError") as caught:
        await world.collect(world.session)
    assert KEY not in str(caught.value) and len(world.calls) == 1
    run = await world.session.scalar(select(CollectionRun))
    assert (run.trigger, run.status, run.error_message) == ("dagster_kric_routes", "failed", "KricAuthError")
    world.now += timedelta(hours=19)
    assert (await world.collect(world.session))["status"] == "skipped" and world.calls == []


async def test_renamed_source_field_stops_the_run(world):
    rows = [{**_row("01", "2", 1, "201", "가")} for _ in range(2)]
    for row in rows:
        row["stationNm"] = row.pop("stinNm")
    world.answers = {key: _ok([{**row, "mreaWideCd": key[0], "lnCd": key[1]} for row in rows])
                     for key in (("01", "2"), ("02", "K6"), ("02", "1"))}
    result = await world.collect(world.session)
    assert (result["status"], result["error_code"]) == ("failed", "SOURCE_SCHEMA_DRIFT") and len(world.calls) == 1
    run = await world.session.scalar(select(CollectionRun))
    assert "stinNm" in run.error_message and KEY not in run.error_message
    world.now += timedelta(hours=1)
    assert (await world.collect(world.session))["status"] == "skipped" and world.calls == []


async def test_timetable_lease_blocks_route_calls(world):
    if not world.settings.database_url.startswith("postgresql"):
        pytest.skip("수집 잠금은 PostgreSQL advisory lock이다")
    async with world.factory() as other, kric_lease(other) as acquired:
        assert acquired
        assert (await world.collect(world.session))["reason"] == "another KRIC batch is active"
    assert world.calls == []


async def test_disabled_or_unconfigured_collection_does_nothing(world):
    world.settings.kric_service_key = None
    assert (await world.collect(world.session))["status"] == "skipped" and world.calls == []
