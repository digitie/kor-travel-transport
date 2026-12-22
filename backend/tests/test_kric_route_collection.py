"""KRIC 노선 순서 수집: 대상 선정, 주기, 멈추는 조건, 마지막 정상본 보존, 이웃 역 확인."""
from collections import Counter
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from kric import KricClient
from sqlalchemy import delete, select

from app.db.session import create_engine_and_session_factory, init_database
from app.models import CollectionRun, KricRouteSnapshot, KricStationCode, KricTimetableSnapshot, RawApiResponse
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
        self.sleep, self.call_seconds = AsyncMock(side_effect=self.wait), 0

    async def wait(self, seconds):
        """호출 간격만큼 시계를 흘린다."""
        self.now += timedelta(seconds=seconds)

    async def lines(self, session, count):
        """기존 역을 지우고 노선 `count`개(L0, L1, …)만 남긴다."""
        await session.execute(delete(KricStationCode))
        keys = [("01", f"L{index}") for index in range(count)]
        session.add_all(KricStationCode(operator_code="S1", line_code=line, station_code=station, operator_name="기관",
                                        line_name=line, station_name=name, active=True, last_seen_at=START)
                        for _, line in keys for station, name in (("101", "가"), ("102", "나")))
        await session.commit()
        return keys

    def respond(self, request):
        key = (request.url.params["mreaWideCd"], request.url.params["lnCd"])
        self.calls.append(key)
        self.now += timedelta(seconds=self.call_seconds)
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
        "station_code": "102", "station_name": "나", "next_verified": False}
    receipts = (await world.session.scalars(select(RawApiResponse))).all()
    assert {row.parse_status for row in receipts} == {"success"} and all(KEY not in (row.body_text or "") for row in receipts)

    world.now = START + timedelta(days=6, hours=19)
    assert (await world.collect(world.session))["status"] == "skipped" and world.calls == []
    world.now = START + timedelta(days=7)
    assert (await world.collect(world.session))["stored_route_count"] == 3


async def test_every_line_comes_due_in_the_same_weekly_run(world):
    # 노선마다 시도 시각이 늦어지고(호출과 간격) 다음 주 실행이 1분 일찍 시작해도 하루씩 밀리지 않는다.
    keys, world.call_seconds = await world.lines(world.session, 6), 20
    for week in range(3):
        world.now = START + timedelta(days=7 * week, minutes=-week)
        assert (await world.collect(world.session))["stored_route_count"] == 6 and world.calls == keys
        world.now = START + timedelta(days=7 * week + 6, hours=16)
        assert (await world.collect(world.session))["status"] == "skipped"


async def test_broken_lines_never_block_the_others(world):
    keys = await world.lines(world.session, 8)
    nameless = _row(*keys[0], 1, "101", None)
    no_sequence = {**_row(*keys[1], 1, "101", "가"), "stinConsOrdr": None}
    world.answers = {keys[0]: _ok([nameless]), keys[1]: _ok([no_sequence]),
                     **dict.fromkeys(keys[2:5], httpx.Response(500))}
    stored = {}
    for day in range(16):
        world.now = START + timedelta(days=day)
        await world.collect(world.session)
        for key, row in (await _saved(world.session)).items():
            if row.outcome == "stored":
                stored.setdefault(key, set()).add(row.collected_at)
        if day == 0:
            # 자료 문제 두 개는 그 노선의 실패다. 서버 장애가 세 번 이어지면 멈춘다.
            assert world.calls == keys[:5]
        if day == 1:
            # 부른 적 없는 노선이 먼저다.
            assert world.calls[:3] == keys[5:]
    # 정상 노선은 계속 실패하는 다섯 노선과 무관하게 매주 갱신된다.
    assert set(stored) == set(keys[5:]) and all(len(times) == 3 for times in stored.values())


async def test_oldest_attempt_goes_first_within_the_call_limit(world):
    keys = await world.lines(world.session, 5)
    world.settings.kric_timetable_max_calls = 2
    seen = []
    for day in range(3):
        world.now = START + timedelta(days=day)
        result = await world.collect(world.session)
        assert len(world.calls) == result["attempted_route_count"] <= 2
        seen += world.calls
    assert seen == keys and result["deferred_route_count"] == 0
    # 일주일 뒤에도 시도한 지 오래된 순서다.
    order = {("01", "L0"): 1, ("01", "L1"): 3, ("01", "L2"): 0, ("01", "L3"): 4, ("01", "L4"): 2}
    for key, row in (await _saved(world.session)).items():
        row.attempted_at = START + timedelta(hours=order[key])
    await world.session.commit()
    world.now, world.settings.kric_timetable_max_calls = START + timedelta(days=9), 3
    await world.collect(world.session)
    assert world.calls == [("01", "L2"), ("01", "L0"), ("01", "L4")]


async def test_outage_stops_after_three_and_resets_on_success(world):
    keys = await world.lines(world.session, 7)
    down = httpx.Response(503)
    world.answers = {keys[0]: down, keys[1]: down, keys[3]: down, keys[4]: httpx.Response(200, text="<html>점검</html>"),
                     keys[5]: down}
    result = await world.collect(world.session)
    assert world.calls == keys[:6] and (result["status"], result["deferred_route_count"]) == ("partial", 1)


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


async def test_renamed_source_field_is_reported_without_losing_other_lines(world):
    row = _row("01", "2", 1, "201", "가")
    row["stationNm"] = row.pop("stinNm")
    world.answers = {("01", "2"): _ok([row])}
    result = await world.collect(world.session)
    assert (result["status"], result["error_code"], result["stored_route_count"]) == ("partial", "SOURCE_SCHEMA_DRIFT", 2)
    run = await world.session.scalar(select(CollectionRun))
    assert "stinNm" in run.error_message and KEY not in run.error_message
    receipts = {row.request_params_json["line_code"]: row.parse_status
                for row in (await world.session.scalars(select(RawApiResponse))).all()}
    assert receipts == {"2": "schema_drift", "K6": "success", "1": "success"}
    # 다음 날에는 그 노선만 다시 부른다.
    world.now += timedelta(days=1)
    await world.collect(world.session)
    assert world.calls == [("01", "2")]


async def test_neighbors_follow_the_stored_timetable(world):
    ids = {row.station_code: row.id for row in (await world.session.scalars(
        select(KricStationCode).where(KricStationCode.line_code == "2"))).all()}
    world.answers = {("01", "2"): _ok([_row("01", "2", 1, "201", "가"), _row("01", "2", 2, "202", "나")])}

    async def save(station, clock):
        world.session.add(KricTimetableSnapshot(station_id=ids[station], day_code="8", collected_at=START, items_json=[
            {"train_number": "2001", "departure_time": clock, "origin_station_code": "201", "terminal_station_code": "202"}]))
        await world.session.commit()

    async def verified():
        return [stop["next_verified"] for stop in (await _saved(world.session))[("01", "2")].stops_json]

    await save("201", "060000")
    assert (await world.collect(world.session))["verified_neighbor_count"] == 0 and await verified() == [False, False]
    # 노선을 부르지 않은 날에도 그 사이 저장된 시간표로 다시 확인한다.
    await save("202", "060200")
    world.now += timedelta(hours=1)
    result = await world.collect(world.session)
    assert (result["status"], result["verified_neighbor_count"], result["route_stop_count"]) == ("skipped", 1, 6)
    assert result["outdated_review_routes"] == ["01:2", "02:1"]  # 직접 확인한 때와 역 목록이 다른 노선은 실행 결과에 남는다.
    assert world.calls == [] and await verified() == [True, False]
    # 새로 받은 노선은 저장할 때 이미 확인돼 있다(다음 실행까지 비지 않는다).
    world.now = START + timedelta(days=7)
    service = KricRouteCollectionService
    original, service._verify_saved = service._verify_saved, AsyncMock(return_value={})
    try:
        await world.collect(world.session)
    finally:
        service._verify_saved = original
    assert world.calls and await verified() == [True, False]


async def test_timetable_lease_blocks_route_calls(world):
    if not world.settings.database_url.startswith("postgresql"):
        pytest.skip("수집 잠금은 PostgreSQL advisory lock이다")
    async with world.factory() as other, kric_lease(other) as acquired:
        assert acquired
        assert (await world.collect(world.session))["reason"] == "another KRIC batch is active"
    assert world.calls == []
    run = await world.session.scalar(select(CollectionRun))
    assert (run.status, run.trigger, run.error_message) == ("skipped", "dagster_kric_routes", "another KRIC batch is active")


async def test_skip_record_does_not_hide_an_authentication_failure(world):
    world.answers = dict.fromkeys([("01", "2"), ("02", "K6"), ("02", "1")], DENIED)
    with pytest.raises(RuntimeError):
        await world.collect(world.session)
    world.now += timedelta(hours=1)
    world.session.add(CollectionRun(started_at=world.now, finished_at=world.now, status="skipped",
                                    trigger="dagster_kric_routes", error_message="another KRIC batch is active"))
    await world.session.commit()
    world.now += timedelta(hours=1)
    assert (await world.collect(world.session))["reason"] == "KRIC route retry interval has not elapsed" and world.calls == []


async def test_disabled_or_unconfigured_collection_does_nothing(world):
    world.settings.kric_service_key = None
    assert (await world.collect(world.session))["status"] == "skipped" and world.calls == []
