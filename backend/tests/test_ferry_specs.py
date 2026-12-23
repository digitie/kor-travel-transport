"""여객선 제원을 배마다 갱신하는 순서와 저장 규칙. 실제 HTTP 전송은 하지 않는다."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from kric import KricRateLimitError, KricServerError
from sqlalchemy import select, update

from app.core.time_utils import serialize_utc
from app.mobility import publish
from app.models import FerryVesselSpec, ProviderDailyCalls
from app.services import ferry_specs, mobility_progress
from app.services import mobility_collection as source

DAY1 = datetime(2027, 1, 3, 20, 30, tzinfo=UTC)  # KST 1월 4일 05:30
STATUS, SPECS = "get-ferry-route-info-v4", "get-psnshpspec-v3"


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=DAY1)
    for module in (source, mobility_progress, ferry_specs):
        monkeypatch.setattr(module, "now_utc", lambda: now.value)
    return now


@pytest.fixture
def komsa(monkeypatch, clock):
    """`ships`는 운항상태 목록(코드 → 이름)이다. `asked`는 제원을 물은 이름, `reply`는 이름별 응답을 바꾼다. `took`은 제원 한 번에 걸린 시간이다.

    `sailed`를 주면 운항상태에는 그 배만 나온다."""
    state = SimpleNamespace(ships={f"{i:03d}": f"선박{i:03d}" for i in range(7)}, asked=[], statuses=0, reply={},
                            capacity="100", took=timedelta(0), sailed=None)

    async def respond(self, request, **kwargs):
        params, operation = request.url.params, request.url.path.split("/")[-1]
        code = "200"
        if operation == STATUS:
            state.statuses += 1
            rows = [{"psnshp_cd": key, "psnshp_nm": name, "rlvt_ymd": params["rlvtYmd"], "sail_tm": "1030",
                     "lcns_seawy_cd": "L", "nvg_seawy_cd": "N", "nvg_stts_cd": "01"} for key, name in (state.ships if state.sailed is None else state.sailed).items()]
        else:
            assert operation == SPECS
            name = params["psnshpNm"]
            state.asked.append(name)
            clock.value += state.took
            answer = state.reply.get(name)
            if isinstance(answer, str):
                code, rows = answer, []
            elif answer is not None:
                rows = answer
            else:
                rows = [{"psnshp_cd": key, "psnshp_nm": name, "pasngr_pscp_cnt": state.capacity}
                        for key, ship in state.ships.items() if ship == name]
        return httpx.Response(200, request=request, json={"response": {"header": {"resultCode": code}, "body": {
            "items": {"item": rows}, "totalCount": len(rows), "pageNo": 1}}})

    async def no_wait(_seconds):
        pass

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    monkeypatch.setattr(source.asyncio, "sleep", no_wait)
    return state


@pytest.fixture
def run(client, clock, komsa):
    """하루를 돌리고 (받은 수, report, 물은 이름)을 준다. 다음 호출은 다음 날이다."""
    async def once(*, limit=100, per_day=2, **kwargs):
        komsa.asked.clear()
        report = {}
        try:
            count = await source.collect(client.app.state.session_factory, "specs", "private", komsa_daily_limit=limit,
                                         specs_per_day=per_day, report=report, **kwargs)
        finally:
            clock.value += timedelta(days=1)
        return count, report, list(komsa.asked)
    return once


async def _rows(client):
    async with client.app.state.session_factory() as session:
        return {row.vessel_code: row for row in await session.scalars(select(FerryVesselSpec))}


def _names(*numbers):
    return [f"선박{i:03d}" for i in numbers]


async def test_first_fill_uses_the_daily_limit_then_two_vessels_a_day_take_turns(client, clock, komsa, run):
    komsa.took = timedelta(seconds=1)  # 같은 날 물은 배끼리도 물은 차례대로 돈다
    count, report, asked = await run(limit=4)
    assert (count, asked) == (4, _names(0, 1, 2, 3))
    assert report == {"received": 4, "failed_vessels": 0, "waiting_vessels": 3, "missing_vessels": 3, "total": 7,
                      "daily_limit_reached": True}
    # 다 받을 때까지 기다리지 않고 받은 배부터 보인다.
    page = client.get("/v1/transport/mobility/specs").json()
    assert [item["vessel_name"] for item in page["items"]] == _names(0, 1, 2, 3)

    # 남은 배를 먼저 받고, 한도가 남으면 가장 오래된 배로 이어진다.
    assert (await run(limit=4))[2] == _names(4, 5, 6, 0)
    assert (await run())[2] == _names(1, 2)
    assert (await run())[2] == _names(3, 4)
    assert (await run())[2] == _names(5, 6)
    assert (await run())[2] == _names(0, 1)
    assert (await run(per_day=3))[2] == _names(2, 3, 4)


async def _forecast(client, ships, at):
    async with client.app.state.session_factory.begin() as session:
        await publish(session, "forecast", [{"vessel_code": code, "vessel_name": name} for code, name in ships.items()], at)


async def test_vessels_that_have_not_sailed_yet_come_from_the_saved_forecast(client, clock, komsa, run):
    """새벽의 운항상태에 두 척뿐이어도 예보의 배를 하루 한도 안에서 모두 채운 뒤 두 척씩 돈다."""
    everyone = dict(komsa.ships)
    await _forecast(client, everyone, DAY1 - timedelta(hours=22))
    sailed = {code: everyone[code] for code in ("000", "001")}
    komsa.sailed = sailed
    count, report, asked = await run(limit=4)
    assert (count, asked) == (4, _names(0, 1, 2, 3))
    assert (report["waiting_vessels"], report["total"]) == (3, 7)
    count, report, asked = await run()
    assert asked[:3] == _names(4, 5, 6) and report["waiting_vessels"] == 0
    assert len((await run())[2]) == 2

    # 예보에서 빠진 배도 저장된 목록에 남고, 새 배는 바로 받는다.
    komsa.ships = {**everyone, "100": "새 배"}
    await _forecast(client, {"100": "새 배"}, clock.value - timedelta(hours=22))
    count, report, asked = await run()
    assert asked[0] == "새 배" and report["total"] == 8
    assert len(client.get("/v1/transport/mobility/specs").json()["items"]) == 8


async def test_specs_continue_before_the_first_departure_but_not_without_any_list(client, clock, komsa, run):
    komsa.sailed = {}
    with pytest.raises(ValueError):
        await run()
    assert await _rows(client) == {} and komsa.asked == []
    await _forecast(client, komsa.ships, clock.value - timedelta(hours=22))
    assert (await run())[0] == 7


async def test_an_old_forecast_neither_renames_a_vessel_nor_makes_it_look_recent(client, clock, komsa, run):
    old = DAY1 - timedelta(days=100)
    await _forecast(client, {"000": "옛 이름", "900": "그만둔 배"}, old)
    await run()
    await run()
    rows = await _rows(client)
    assert rows["000"].vessel_name == "선박000"
    assert serialize_utc(rows["900"].last_seen_at) == old
    # 90일 넘게 확인하지 못한 배는 묻지 않는다.
    assert rows["900"].attempted_at is None


async def test_only_the_refreshed_vessel_changes_and_shows_its_own_time(client, clock, komsa, run):
    await run()
    komsa.capacity = "200"
    second = clock.value
    count, report, _ = await run()
    assert count == 2 and report["daily_limit_reached"] is False
    page = client.get("/v1/transport/mobility/specs?limit=3").json()
    assert [item["passenger_capacity"] for item in page["items"]] == ["200", "200", "100"]
    times = [datetime.fromisoformat(item["collected_at"]) for item in page["items"]]
    assert times == [second, second, DAY1]
    assert datetime.fromisoformat(page["collected_at"]) == second and page["has_more"] is True
    found = client.get("/v1/transport/mobility/specs", params={"q": "선박006"}).json()
    assert [item["vessel_code"] for item in found["items"]] == ["006"] and found["has_more"] is False

    # 여객선 운항에 붙는 제원도 그 배의 수집 시각을 말한다.
    async with client.app.state.session_factory.begin() as session:
        await publish(session, "ferry", [{"vessel_code": "006", "vessel_name": "선박006"}], second)
    ferry, = client.get("/v1/transport/mobility/ferry").json()["items"]
    assert ferry["spec"]["passenger_capacity"] == "100"
    assert datetime.fromisoformat(ferry["spec"]["collected_at"]) == DAY1


@pytest.mark.parametrize("answer", ["99", [], [{"psnshp_cd": "999", "psnshp_nm": "다른 배"}],
                                    [{"psnshp_cd": "000", "psnshp_nm": "선박000", "pasngr_pscp_cnt": n} for n in "12"]])
async def test_bad_answer_keeps_the_old_value_and_does_not_block_the_next_vessel(client, clock, komsa, run, answer):
    await run()
    komsa.capacity, komsa.reply["선박000"] = "200", answer
    count, report, asked = await run()
    assert (count, report["failed_vessels"], asked) == (1, 1, _names(0, 1))
    rows = await _rows(client)
    assert rows["000"].payload["passenger_capacity"] == "100" and serialize_utc(rows["000"].collected_at) == DAY1
    assert rows["000"].failures == 1 and rows["001"].payload["passenger_capacity"] == "200"
    # 계속 실패해도 다음 날은 다음 두 척이다.
    assert (await run())[2] == _names(2, 3)


async def test_vessel_without_specs_stops_being_asked_first(client, clock, komsa, run):
    komsa.reply["선박003"] = []
    _, report, asked = await run()
    assert asked == _names(*range(7)) and (report["failed_vessels"], report["missing_vessels"]) == (1, 1)
    for _ in range(ferry_specs.FIRST_ATTEMPTS - 1):
        assert (await run())[2][0] == "선박003"
    _, report, asked = await run()
    assert "선박003" not in asked and len(asked) == 2
    assert (report["waiting_vessels"], report["missing_vessels"]) == (0, 1)
    assert "선박003" not in str(client.get("/v1/transport/mobility/specs").json())


async def test_new_vessel_is_received_on_the_day_it_appears(client, clock, komsa, run):
    await run()
    komsa.ships["900"] = "새 배"
    assert (await run())[2] == ["새 배", *_names(0, 1)]


async def test_vessel_missing_from_the_list_stays_for_a_season(client, clock, komsa, run):
    await run()
    gone = komsa.ships.pop("000")
    # 운항상태에 없는 날에도 차례대로 받고 그대로 보인다.
    komsa.reply[gone] = [{"psnshp_cd": "000", "psnshp_nm": gone, "pasngr_pscp_cnt": "100"}]
    assert (await run())[2] == _names(0, 1)
    clock.value = DAY1 + ferry_specs.UNSEEN_AFTER
    await run()
    assert gone in str(client.get("/v1/transport/mobility/specs").json())
    clock.value = DAY1 + ferry_specs.UNSEEN_AFTER + timedelta(days=1)
    for _ in range(4):
        assert gone not in (await run())[2]
    assert gone not in str(client.get("/v1/transport/mobility/specs").json())
    # 행은 지우지 않으므로 다시 나오면 옛 값부터 보이고, 가장 오래된 배라 바로 다시 받는다.
    assert "000" in await _rows(client)
    komsa.ships["000"] = gone
    assert (await run())[2][0] == gone


async def test_stopped_collection_does_not_hide_the_specs(client, clock, komsa, run):
    await run()
    clock.value += timedelta(days=400)
    assert len(client.get("/v1/transport/mobility/specs").json()["items"]) == 7


async def test_same_name_vessels_share_one_call_and_a_shared_code_is_one_row(client, clock, komsa, run):
    komsa.ships = {"1": "같은 배", "2": "같은 배"}
    count, report, asked = await run()
    assert (count, asked, report["total"]) == (2, ["같은 배"], 2)
    async with client.app.state.session_factory() as session:
        await ferry_specs.see(client.app.state.session_factory, {"가": {"9"}, "나": {"9"}}, clock.value, None)
        assert (await session.get(FerryVesselSpec, "9")).vessel_name == "나"


async def test_provider_outage_fails_early_and_keeps_everything(client, clock, komsa, run):
    komsa.ships = {f"{i:03d}": f"선박{i:03d}" for i in range(30)}
    await run()
    before = {code: row.payload for code, row in (await _rows(client)).items()}
    komsa.ships |= {f"9{i:02d}": f"새 배{i:02d}" for i in range(30)}
    komsa.reply = dict.fromkeys(komsa.ships.values(), "99")
    with pytest.raises(KricServerError):
        await run()
    assert len(komsa.asked) == ferry_specs.STOP_AFTER
    first = list(komsa.asked)
    with pytest.raises(KricServerError):
        await run()
    # 다음 날은 아직 묻지 않은 배부터다. 고장이 며칠 이어져도 같은 배만 실패가 쌓이지 않는다.
    assert not set(first) & set(komsa.asked)
    assert {code: row.payload for code, row in (await _rows(client)).items() if code in before} == before


@pytest.mark.parametrize("code", ["22", "23"])
async def test_provider_quota_error_is_a_failure_only_when_nothing_was_received(client, clock, komsa, run, code):
    komsa.reply["선박002"] = code
    count, report, asked = await run()
    assert (count, report["daily_limit_reached"], asked) == (2, True, _names(0, 1, 2))
    # 한도 오류는 그 배의 실패가 아니다.
    assert (await _rows(client))["002"].attempted_at is None
    with pytest.raises(KricRateLimitError):
        await run()
    assert komsa.asked == _names(2)


async def test_ferry_run_and_specs_run_count_the_shared_status_calls_together(client, clock, komsa, run):
    factory = client.app.state.session_factory
    await mobility_progress.reserve_call(factory, source.FERRY_OPERATIONS["status"], 100)
    await run()
    async with factory() as session:
        saved = {row.operation: row.calls for row in await session.scalars(select(ProviderDailyCalls))}
    assert saved == {"komsa/ferry-route-info-v4": 2, "komsa/psnshpspec-v3": 7}


async def test_ended_run_cannot_overwrite_the_replacement(client, clock, komsa, run):
    await run()
    komsa.capacity = "200"

    def revoked():
        if komsa.asked:
            raise RuntimeError("revoked")

    with pytest.raises(RuntimeError, match="revoked"):
        await run(check_owner=revoked)
    rows = await _rows(client)
    assert {row.payload["passenger_capacity"] for row in rows.values()} == {"100"}


async def test_logs_do_not_name_vessels(client, clock, komsa, run, caplog):
    komsa.reply["선박003"] = "99"
    await run()
    assert "reason=not_received" in caplog.text and "선박" not in caplog.text


def test_dagster_run_reports_the_turn_and_fails_when_nothing_is_received(client, clock, komsa, monkeypatch):
    from app.dagster import definitions as dag

    settings = SimpleNamespace(database_url=client.app.state.settings.database_url, data_go_kr_service_key="private",
                               komsa_daily_call_limit=100, komsa_specs_vessels_per_day=2)
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    job, tags = dag.MOBILITY_JOBS["specs"], {"dagster/schedule_name": "mobility_specs_collection_job_schedule"}
    # 같은 달에 매일 돌아도 건너뛰지 않는다.
    for expected in (7, 2):
        result = job.execute_in_process(tags=tags)
        event, = [e for e in result.all_events if e.event_type_value == "STEP_OUTPUT"]
        metadata = {key: value.value for key, value in event.step_output_data.metadata.items()}
        assert (metadata["rows"], metadata["received"], metadata["total"]) == (expected, expected, 7)
        clock.value += timedelta(days=1)
    komsa.reply = dict.fromkeys(komsa.ships.values(), [])
    assert not job.execute_in_process(tags=tags, raise_on_error=False).success


async def test_nothing_received_is_normal_when_the_turn_has_only_vessels_without_specs(client, clock, komsa, run):
    komsa.ships = {"000": "선박000", "001": "선박001", "002": "선박002"}
    komsa.reply = {"선박001": [], "선박002": []}
    for _ in range(ferry_specs.FIRST_ATTEMPTS):
        try:
            await run()
        except (ValueError, ferry_specs.SpecsUnavailable):
            pass
    async with client.app.state.session_factory.begin() as session:
        await session.execute(update(FerryVesselSpec).values(attempted_at=DAY1).where(FerryVesselSpec.vessel_code != "000"))
    count, report, asked = await run()
    assert (count, sorted(asked), report["failed_vessels"]) == (0, _names(1, 2), 2)
