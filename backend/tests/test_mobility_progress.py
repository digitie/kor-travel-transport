"""KOMSA 하루 한도와 이어받기. 실제 HTTP 전송은 하지 않는다."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from kric import KricRateLimitError, KricServerError
from sqlalchemy import delete, func, select

from app.mobility import publish
from app.models import MobilityCheckpoint, MobilityRecord, ProviderDailyCalls
from app.services import mobility_collection as source
from app.services import mobility_progress
from app.services.mobility_progress import (
    CollectionIncomplete,
    CollectionRestart,
    DailyLimitReached,
    Progress,
    reserve_call,
)

DAY1 = datetime(2027, 1, 9, 13, 20, tzinfo=UTC)  # KST 1월 9일 22:20
LIMIT = 20
SHIPS = 29


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=DAY1)
    for module in (source, mobility_progress):
        monkeypatch.setattr(module, "now_utc", lambda: now.value)
    return now


@pytest.fixture
def komsa(monkeypatch):
    """선박 `SHIPS`척. API마다 부른 횟수를 세고, `deny`에 든 API는 한도 오류를 낸다."""
    state = SimpleNamespace(calls=Counter(), deny=set(), past_empty=False, today="20270109", sailed=SHIPS, before=None,
                            sail_tm={},
                            status_day=None, empty=set(), broken=set(), transient=0)

    def ship(i, day, operation):
        return {"psnshp_cd": str(i), "psnshp_nm": f"선박{i}", "rlvt_ymd": day, "sail_tm": state.sail_tm.get(operation, "1030"), "lcns_seawy_cd": "L",
                "nvg_seawy_cd": "N", "nvg_stts_cd": "01", "oport_cd": "P"}

    async def respond(self, request, **kwargs):
        params, operation = request.url.params, request.url.path.split("/")[-1]
        if state.before is not None:
            state.before(operation)
        state.calls[operation] += 1
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        code = "200"
        if operation != "get-ferry-route-info-v4" and state.transient:
            state.transient -= 1
            return httpx.Response(503, request=request)
        if operation in state.empty:
            rows = []
        elif operation in state.deny:
            code, rows = "22", []
        elif operation == "get-ferry-route-info-v4":
            rows = [ship(i, state.status_day or params["rlvtYmd"], operation) for i in range(state.sailed)]
        elif operation == "get-oprt-rt-info-v3":
            rows = [{"lcns_seawy_cd": "L", "nvg_seawy_cd": "N", "nvg_seawy_nm": "항로"}]
        else:
            i = int(params["psnshpNm"].removeprefix("선박"))
            past = params.get("rlvtYmd", state.today) != state.today
            rows = [] if past and state.past_empty else [ship(i, params.get("rlvtYmd"), operation)]
            if i in state.broken:
                code = "99"
        return httpx.Response(200, request=request, json={"response": {"header": {"resultCode": code}, "body": {
            "items": {"item": rows[(page - 1) * size:page * size]}, "totalCount": len(rows), "pageNo": page}}})

    async def no_wait(_seconds):
        pass

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    monkeypatch.setattr(source.asyncio, "sleep", no_wait)
    return state


@pytest.fixture(autouse=True)
async def forecast(client):
    """매일 07시에 받아 둔 운항예보. 여객선 수를 이 배들과 비교한다."""
    async with client.app.state.session_factory.begin() as session:
        await publish(session, "forecast", [
            {"vessel_code": str(i), "vessel_name": f"선박{i}", "departure_time": "1920" if i else "900"} for i in range(SHIPS)],
                      DAY1 - timedelta(hours=15, minutes=20))


async def _count(factory, model):
    async with factory() as session:
        query = select(func.count()).select_from(model)
        if model is MobilityRecord:
            query = query.where(MobilityRecord.dataset != "forecast")
        return await session.scalar(query)


async def test_ferry_finishes_over_two_days_within_the_daily_limit(client, clock, komsa):
    factory = client.app.state.session_factory
    with pytest.raises(CollectionIncomplete) as stopped:
        await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT)
    assert (stopped.value.stage, stopped.value.done, stopped.value.total) == ("schedule", LIMIT, SHIPS)
    assert await _count(factory, MobilityRecord) == 0
    # 같은 날 다시 돌려도 공급자를 더 부르지 않는다.
    before = komsa.calls.copy()
    with pytest.raises(CollectionIncomplete):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT)
    assert komsa.calls == before and before["get-oprt-schd-info-v2"] == LIMIT

    clock.value = DAY1 + timedelta(days=1)
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT) == SHIPS
    # 운항상태와 항로는 첫날 한 번만 읽고, 선박마다 정확히 한 번씩 물었다.
    assert komsa.calls == {"get-ferry-route-info-v4": 1, "get-oprt-rt-info-v3": 1, "get-oprt-schd-info-v2": SHIPS}
    assert await _count(factory, MobilityCheckpoint) == 0
    async with factory() as session:
        at = await session.scalar(select(MobilityRecord.collected_at).where(MobilityRecord.dataset == "ferry").limit(1))
    assert at.replace(tzinfo=UTC) == DAY1


@pytest.mark.parametrize("past_empty", [False, True])
async def test_ferry_keeps_the_first_day_and_survives_missing_past_schedules(client, clock, komsa, past_empty):
    factory = client.app.state.session_factory
    komsa.past_empty = past_empty
    with pytest.raises(CollectionIncomplete):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT)
    clock.value, komsa.today = DAY1 + timedelta(days=1), "20270110"
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT) == SHIPS
    async with factory() as session:
        rows = [row.payload for row in await session.scalars(
            select(MobilityRecord).where(MobilityRecord.dataset == "ferry"))]
    assert {row["schedule_date"] for row in rows} == {"20270109"}
    assert sum(row["schedule"] is not None for row in rows) == (LIMIT if past_empty else SHIPS)


async def test_provider_denial_keeps_progress_but_no_progress_is_a_failure(client, clock, komsa):
    """한도 오류로 하나도 받지 못한 실행은 이어받는 중으로 숨기지 않고 실패로 남긴다."""
    komsa.deny.add("get-oprt-schd-info-v2")
    with pytest.raises(KricRateLimitError):
        await source.collect(client.app.state.session_factory, "ferry", "private", komsa_daily_limit=LIMIT)
    assert komsa.calls["get-oprt-schd-info-v2"] == 1


async def test_old_progress_is_discarded(client, clock, komsa):
    factory = client.app.state.session_factory
    with pytest.raises(CollectionIncomplete):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT)
    clock.value, komsa.today = DAY1 + timedelta(days=8), "20270117"
    progress = await Progress.open(factory, "ferry", clock.value)
    assert progress.stages == {} and progress.started_at == clock.value and not progress.resumed
    assert await _count(factory, MobilityCheckpoint) == 0


async def test_daily_calls_are_shared_per_operation_and_reset_at_kst_midnight(client, clock):
    factory = client.app.state.session_factory
    clock.value = datetime(2027, 1, 9, 14, 59, tzinfo=UTC)
    for _ in range(2):
        await reserve_call(factory, "komsa/a", 2)
    with pytest.raises(DailyLimitReached):
        await reserve_call(factory, "komsa/a", 2)
    await reserve_call(factory, "komsa/b", 2)
    clock.value += timedelta(minutes=1)
    await reserve_call(factory, "komsa/a", 2)
    assert await _count(factory, ProviderDailyCalls) == 3


async def test_terminated_owner_does_not_save_progress(client, clock, komsa):
    factory = client.app.state.session_factory

    def revoked():
        raise RuntimeError("revoked")

    with pytest.raises(RuntimeError, match="revoked"):
        await source.collect(factory, "ferry", "private", check_owner=revoked)
    assert await _count(factory, MobilityCheckpoint) == 0


async def test_a_few_early_sailings_do_not_replace_the_published_ferries(client, clock, komsa):
    """이른 시각의 운항상태에 두 척만 있으면 이전 자료를 두고, 다음 실행이 운항상태부터 새로 받는다."""
    factory = client.app.state.session_factory
    async with factory.begin() as session:
        await publish(session, "ferry", [{"vessel_code": "0", "vessel_name": "지난달"}], DAY1 - timedelta(days=30))
    komsa.sailed, report = 2, {}
    with pytest.raises(CollectionRestart) as stopped:
        await source.collect(factory, "ferry", "private", komsa_daily_limit=200, report=report)
    assert report == {"reason": "too_few", "forecast_collected_at": "2027-01-08T22:00:00+00:00", "failed_vessels": 0}
    assert (stopped.value.stage, stopped.value.done, stopped.value.total) == ("status", 2, SHIPS)
    assert komsa.calls == {"get-ferry-route-info-v4": 1}
    assert await _count(factory, MobilityCheckpoint) == 0
    async with factory() as session:
        kept, = await session.scalars(select(MobilityRecord).where(MobilityRecord.dataset == "ferry"))
        assert kept.payload["vessel_name"] == "지난달"

    komsa.sailed = SHIPS
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=200) == SHIPS


@pytest.mark.parametrize(("status", "schedule"), [("530", "0530"), ("530", "530"), ("0530", "530")])
async def test_morning_departure_joins_its_schedule_whatever_the_width(client, clock, komsa, status, schedule):
    """운항상태는 아침 출항을 세 자리로 준다. 자릿수가 달라 스케줄을 잃지 않는다."""
    factory = client.app.state.session_factory
    komsa.sail_tm = {"get-ferry-route-info-v4": status, "get-oprt-schd-info-v2": schedule}
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=200) == SHIPS
    async with factory() as session:
        rows = [row.payload for row in await session.scalars(
            select(MobilityRecord).where(MobilityRecord.dataset == "ferry"))]
    assert {row["departure_time"] for row in rows} == {"0530"} and all(row["schedule"] for row in rows)


@pytest.mark.parametrize("past_empty", [False, True])
async def test_a_run_that_crosses_midnight_keeps_the_day_it_started(client, clock, komsa, past_empty):
    """23:55에 시작해 배 18척을 받고 자정을 넘긴다. 기준일은 그대로이고 호출은 실제로 부른 날에 센다."""
    factory = client.app.state.session_factory
    clock.value, komsa.past_empty = datetime(2027, 1, 9, 14, 55, tzinfo=UTC), past_empty

    def before(operation):
        if operation == "get-oprt-schd-info-v2" and komsa.calls[operation] == 18:
            clock.value, komsa.today = datetime(2027, 1, 9, 15, 1, tzinfo=UTC), "20270110"

    komsa.before = before
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT) == SHIPS
    async with factory() as session:
        rows = [row.payload for row in await session.scalars(
            select(MobilityRecord).where(MobilityRecord.dataset == "ferry"))]
        calls = {row.day.isoformat(): row.calls for row in await session.scalars(select(ProviderDailyCalls).where(
            ProviderDailyCalls.operation == source.FERRY_OPERATIONS["schedule"]))}
    assert {row["schedule_date"] for row in rows} == {"20270109"}
    # 부르기 직전에 센다. 19번째 호출은 자정 전에 세고 나갔다.
    assert calls == {"2027-01-09": 19, "2027-01-10": SHIPS - 19}
    assert sum(row["schedule"] is not None for row in rows) == (18 if past_empty else SHIPS)


async def test_a_run_that_starts_after_midnight_waits_for_the_evening(client, clock, komsa):
    """앞 작업을 기다리다 자정을 넘겨 시작하면 새 날짜의 배가 거의 없다. 게시하지 않고 그날 저녁에 처음부터 받는다."""
    factory = client.app.state.session_factory
    clock.value, komsa.today, komsa.sailed = datetime(2027, 1, 9, 15, 5, tzinfo=UTC), "20270110", 1
    with pytest.raises(CollectionRestart):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=200)
    clock.value, komsa.sailed = DAY1 + timedelta(days=1), SHIPS
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=200) == SHIPS
    async with factory() as session:
        dates = {row.payload["schedule_date"] for row in await session.scalars(
            select(MobilityRecord).where(MobilityRecord.dataset == "ferry"))}
    assert dates == {"20270110"}


async def test_three_evenings_when_the_daily_limit_is_small(client, clock, komsa):
    """세 번 나눠 받아도 배마다 한 번씩만 묻고 첫날을 기준일로 게시한다."""
    factory, done = client.app.state.session_factory, []
    for evening in range(2):
        clock.value, komsa.today = DAY1 + timedelta(days=evening), f"202701{9 + evening:02d}"
        with pytest.raises(CollectionIncomplete) as stopped:
            await source.collect(factory, "ferry", "private", komsa_daily_limit=12)
        done.append(stopped.value.done)
    assert done == [12, 24]
    clock.value, komsa.today = DAY1 + timedelta(days=2), "20270111"
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=12) == SHIPS
    assert komsa.calls == {"get-ferry-route-info-v4": 1, "get-oprt-rt-info-v3": 1, "get-oprt-schd-info-v2": SHIPS}


@pytest.mark.parametrize(("sailed", "accepted"), [(23, False), (24, True)])
async def test_ferry_size_boundary(client, clock, komsa, sailed, accepted):
    """29척의 80%는 23.2척이다. 쉬는 배가 몇 척 있는 날은 게시한다."""
    factory, komsa.sailed = client.app.state.session_factory, sailed
    if accepted:
        assert await source.collect(factory, "ferry", "private", komsa_daily_limit=200) == sailed
    else:
        with pytest.raises(CollectionRestart):
            await source.collect(factory, "ferry", "private", komsa_daily_limit=200)


async def test_ferry_is_not_published_without_a_forecast_to_compare(client, clock, komsa):
    factory = client.app.state.session_factory
    async with factory.begin() as session:
        await session.execute(delete(MobilityRecord))
    with pytest.raises(ValueError):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=200)
    assert await _count(factory, MobilityRecord) == await _count(factory, MobilityCheckpoint) == 0


@pytest.mark.parametrize(("last", "kst", "accepted"), [
    ("1920", (13, 0), False), ("1920", (19, 20), False), ("1920", (19, 21), True),
    ("2330", (21, 59), False), ("2330", (22, 20), True),
])
async def test_ferry_waits_for_the_last_departure(client, clock, komsa, last, kst, accepted):
    """배마다 첫 편이 떠난 낮에는 배 수가 다 차도 오후 편이 없다. 손으로 돌려도 부르지 않고 이달 자료를 확정하지 않는다."""
    factory, hour, report = client.app.state.session_factory, kst[0], {}
    async with factory.begin() as session:
        await session.execute(delete(MobilityRecord))
        await publish(session, "forecast", [
            {"vessel_code": str(i), "vessel_name": f"선박{i}", "departure_time": "0900"} for i in range(SHIPS)
        ] + [{"vessel_code": "0", "vessel_name": "선박0", "departure_time": last}], DAY1 - timedelta(hours=15, minutes=20))
    clock.value = datetime(2027, 1, 9, hour - 9, kst[1], tzinfo=UTC)
    if accepted:
        assert await source.collect(factory, "ferry", "private", komsa_daily_limit=200, report=report) == SHIPS
        assert report["forecast_collected_at"] and "reason" not in report
    else:
        with pytest.raises(CollectionRestart):
            await source.collect(factory, "ferry", "private", komsa_daily_limit=200, report=report)
        assert report["reason"] == "too_early" and not komsa.calls
        assert not await source.finished_this_month(factory, "ferry")


@pytest.mark.parametrize("last_day", [False, True])
def test_dagster_reports_too_few_ferries(client, clock, komsa, monkeypatch, last_day):
    from app.dagster import definitions as dag

    settings = SimpleNamespace(database_url=client.app.state.settings.database_url, data_go_kr_service_key="private",
                               komsa_daily_call_limit=LIMIT)
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    komsa.sailed = 2
    if last_day:
        clock.value = DAY1 + timedelta(days=6)
    result = dag.MOBILITY_JOBS["ferry"].execute_in_process(
        tags={"dagster/schedule_name": "mobility_ferry_collection_job_schedule"}, raise_on_error=False)
    assert result.success is not last_day
    if last_day:
        failure, = result.get_step_failure_events()
        metadata = failure.step_failure_data.user_failure_data.metadata
    else:
        event, = [e for e in result.all_events if e.event_type_value == "STEP_OUTPUT"]
        metadata = event.step_output_data.metadata
    assert {key: metadata[key].value for key in ("complete", "restart", "stage", "done", "total")} == {
        "complete": False, "restart": True, "stage": "status", "done": 2, "total": SHIPS}


def test_dagster_reports_partial_and_skips_a_finished_month(client, clock, komsa, monkeypatch):
    from app.dagster import definitions as dag

    settings = SimpleNamespace(database_url=client.app.state.settings.database_url, data_go_kr_service_key="private",
                               komsa_daily_call_limit=LIMIT)
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    job, tags = dag.MOBILITY_JOBS["ferry"], {"dagster/schedule_name": "mobility_ferry_collection_job_schedule"}

    def run():
        result = job.execute_in_process(tags=tags)
        event, = [e for e in result.all_events if e.event_type_value == "STEP_OUTPUT"]
        return {key: value.value for key, value in event.step_output_data.metadata.items()}

    first = run()
    assert (first["complete"], first["done"], first["total"]) == (False, LIMIT, SHIPS)
    clock.value = DAY1 + timedelta(days=1)
    assert run()["rows"] == SHIPS
    before = komsa.calls.copy()
    clock.value = DAY1 + timedelta(days=2)
    assert "skipped" in run() and komsa.calls == before


@pytest.mark.parametrize("fault", ["other-day", "no-status"])
async def test_rejected_response_is_not_saved(client, clock, komsa, fault):
    """거절한 응답을 저장하면 다음 날 공급자가 정상이어도 다시 부르지 않고 그달 내내 실패한다."""
    factory = client.app.state.session_factory
    if fault == "other-day":
        komsa.status_day = "20270108"
    else:
        komsa.empty.add("get-ferry-route-info-v4")
    with pytest.raises(ValueError):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=200)
    komsa.status_day = None
    komsa.empty.clear()
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=200) == SHIPS


@pytest.mark.parametrize("empty", ["facilities", "operations"])
async def test_empty_parking_stage_is_not_saved(client, clock, empty):
    def pages(name):
        async def read(*, page_no, num_of_rows):
            rows = [] if name == empty else [SimpleNamespace(raw={"prk_center_id": "1", "prk_plce_nm": "가"})]
            return SimpleNamespace(total_count=len(rows), page_no=page_no, items=rows, total_pages=1)
        return read

    api = SimpleNamespace(parking_info=SimpleNamespace(facilities=pages("facilities"), operations=pages("operations")))
    progress = await Progress.open(client.app.state.session_factory, "parking-live", DAY1)
    with pytest.raises(ValueError):
        await source.lots(api, True, DAY1, progress=progress)
    assert empty not in progress.stages


async def test_unpublishable_result_does_not_leave_a_checkpoint(client, clock, monkeypatch):
    factory = client.app.state.session_factory

    async def nameless(_client, _live, _at, *, progress, **_kwargs):
        async def rows():
            return [["1", None]]
        await progress.stage("facilities", rows)
        return []

    monkeypatch.setattr(source, "lots", nameless)
    with pytest.raises(ValueError, match="빈 수집 결과"):
        await source.collect(factory, "parking-live", "private")
    assert await _count(factory, MobilityCheckpoint) == 0


async def test_ferry_restarts_instead_of_publishing_mostly_empty_schedules(client, clock, komsa):
    """첫날 두 척만 받고 멈춘 뒤 지난 날짜가 비면, 그 자료로 정상본을 덮지 않고 그날 기준으로 다시 받는다."""
    factory = client.app.state.session_factory
    komsa.past_empty = True
    clock.value = DAY1 - timedelta(days=30)
    komsa.today = "20261210"
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=200) == SHIPS

    clock.value, komsa.today = DAY1, "20270109"
    with pytest.raises(CollectionIncomplete):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=2)
    clock.value, komsa.today = DAY1 + timedelta(days=1), "20270110"
    with pytest.raises(CollectionRestart):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT)
    assert await _count(factory, MobilityCheckpoint) == 0
    async with factory() as session:
        rows = [row.payload for row in await session.scalars(
            select(MobilityRecord).where(MobilityRecord.dataset == "ferry"))]
    assert {row["schedule_date"] for row in rows} == {"20261210"} and all(row["schedule"] for row in rows)

    clock.value, komsa.today = DAY1 + timedelta(days=2), "20270111"
    with pytest.raises(CollectionIncomplete) as stopped:
        await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT)
    assert stopped.value.done == LIMIT
    clock.value, komsa.today = DAY1 + timedelta(days=3), "20270112"
    report = {}
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT, report=report) == SHIPS
    assert report == {"past_schedule_empty": SHIPS - LIMIT, "failed_vessels": 0}


@pytest.mark.parametrize("over", [0, 1])
async def test_past_empty_limit_counts_retries_and_skipped_vessels(client, clock, komsa, over):
    """하루에 못 받는 수에 재시도 3번과 건너뛴 선박 3척을 더한 만큼까지는 게시한다."""
    factory = client.app.state.session_factory
    allowed = SHIPS - LIMIT + 3 + 3
    komsa.past_empty = True
    with pytest.raises(CollectionIncomplete):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=SHIPS - allowed - over)
    clock.value, komsa.today = DAY1 + timedelta(days=1), "20270110"
    report = {}
    if over:
        with pytest.raises(CollectionRestart):
            await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT, report=report)
        assert await _count(factory, MobilityRecord) == 0
    else:
        assert await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT, report=report) == SHIPS
        assert report["past_schedule_empty"] == allowed


async def test_recorded_calls_match_every_request(client, clock, komsa):
    """두 자료가 함께 쓰는 상태 API와 재시도까지 실제로 부른 만큼 세어야 공급자 한도를 넘지 않는다."""
    factory = client.app.state.session_factory
    komsa.transient = 1
    await source.collect(factory, "ferry", "private", komsa_daily_limit=200)
    await source.collect(factory, "specs", "private", komsa_daily_limit=200)
    await source.collect(factory, "specs", "private", "선박1", komsa_daily_limit=200)
    async with factory() as session:
        saved = {row.operation: row.calls for row in await session.scalars(select(ProviderDailyCalls))}
    assert komsa.calls == {
        "get-ferry-route-info-v4": saved["komsa/ferry-route-info-v4"],
        "get-oprt-rt-info-v3": saved["komsa/oprt-rt-info-v3"],
        "get-oprt-schd-info-v2": saved["komsa/oprt-schd-info-v2"],
        "get-psnshpspec-v3": saved["komsa/psnshpspec-v3"],
    }
    assert saved["komsa/ferry-route-info-v4"] == 2 and saved["komsa/oprt-rt-info-v3"] == 2
    assert saved["komsa/psnshpspec-v3"] == SHIPS + 1


async def test_same_month_of_last_year_is_not_this_month(client, clock, komsa):
    factory = client.app.state.session_factory
    await source.collect(factory, "ferry", "private", komsa_daily_limit=200)
    assert await source.collected_this_month(factory, "ferry")
    clock.value = DAY1.replace(year=2028)
    assert not await source.collected_this_month(factory, "ferry")


async def test_manual_refresh_after_publication_is_finished_by_the_schedule(client, clock, komsa):
    factory = client.app.state.session_factory
    await source.collect(factory, "ferry", "private", komsa_daily_limit=200)
    assert await source.finished_this_month(factory, "ferry")
    clock.value = DAY1 + timedelta(days=1)
    with pytest.raises(CollectionIncomplete):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT)
    clock.value = DAY1 + timedelta(days=2)
    assert not await source.finished_this_month(factory, "ferry")
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT) == SHIPS
    assert await source.finished_this_month(factory, "ferry")


async def test_checkpoint_older_than_the_published_generation_is_discarded(client, clock, komsa):
    """게시가 거절할 저장본이다. 이어받으면 남은 호출을 다 쓰고 실패한다."""
    factory = client.app.state.session_factory
    await source.collect(factory, "ferry", "private", komsa_daily_limit=200)
    old = Progress("ferry", DAY1 - timedelta(days=1), factory)

    async def rows():
        return []

    await old.stage("status", rows)
    assert await source.finished_this_month(factory, "ferry")
    progress = await Progress.open(factory, "ferry", DAY1 + timedelta(hours=1))
    assert progress.stages == {} and await _count(factory, MobilityCheckpoint) == 0


async def test_one_bad_vessel_does_not_block_the_others(client, clock, komsa):
    factory = client.app.state.session_factory
    komsa.broken.add(1)
    with pytest.raises(KricServerError):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=200)
    assert komsa.calls["get-oprt-schd-info-v2"] == SHIPS
    komsa.broken.clear()
    assert await source.collect(factory, "ferry", "private", komsa_daily_limit=200) == SHIPS
    assert komsa.calls["get-oprt-schd-info-v2"] == SHIPS + 1


async def test_many_bad_vessels_stop_the_run(client, clock, komsa):
    komsa.broken.update(range(SHIPS))
    with pytest.raises(KricServerError):
        await source.collect(client.app.state.session_factory, "ferry", "private", komsa_daily_limit=200)
    assert komsa.calls["get-oprt-schd-info-v2"] == mobility_progress.ITEM_FAILURES + 1


@pytest.mark.parametrize(("day", "succeeds"), [(14, True), (15, False)])
def test_unfinished_month_fails_on_its_last_scheduled_day(client, clock, komsa, monkeypatch, day, succeeds):
    from app.dagster import definitions as dag

    settings = SimpleNamespace(database_url=client.app.state.settings.database_url, data_go_kr_service_key="private",
                               komsa_daily_call_limit=LIMIT)
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    clock.value = datetime(2027, 1, day, 13, 20, tzinfo=UTC)
    result = dag.MOBILITY_JOBS["ferry"].execute_in_process(raise_on_error=False)
    assert result.success is succeeds
    if not succeeds:
        failure = result.failure_data_for_node("collect_mobility_ferry").user_failure_data
        assert failure.metadata["done"].value == LIMIT and "이달" in failure.description


@pytest.mark.parametrize("limit", [LIMIT, 200])
def test_run_reports_vessels_it_could_not_read(client, clock, komsa, monkeypatch, limit):
    """건너뛴 선박이 있는 날 한도에도 걸리면 실행은 성공으로 끝나므로 metadata에 수를 남긴다."""
    from app.dagster import definitions as dag

    komsa.broken.update({0, 1})
    settings = SimpleNamespace(database_url=client.app.state.settings.database_url, data_go_kr_service_key="private",
                               komsa_daily_call_limit=limit)
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    result = dag.MOBILITY_JOBS["ferry"].execute_in_process(raise_on_error=False)
    assert result.success is (limit == LIMIT)
    if result.success:
        event = next(e for e in result.all_events if e.event_type_value == "STEP_OUTPUT")
        metadata = event.event_specific_data.metadata
        assert metadata["done"].value == LIMIT - 2
    else:
        metadata = result.failure_data_for_node("collect_mobility_ferry").user_failure_data.metadata
        assert metadata["error_type"].value.endswith("KricServerError")
    assert metadata["failed_vessels"].value == 2


@pytest.mark.parametrize("dataset", source.RESUMABLE)
def test_checkpoint_lasts_until_the_last_scheduled_day(dataset):
    from app.dagster import definitions as dag

    first = int(dag.MOBILITY_CRONS[dataset].split()[2].split("-")[0])
    assert mobility_progress.MAX_AGE[dataset] > timedelta(days=dag._mobility_last_day(dataset) - first)


def test_a_run_that_passes_midnight_belongs_to_the_day_it_started(clock, monkeypatch):
    """8일 저녁에 시작해 9일에 멈춘 회차는 마지막 날의 실패가 아니다. 9일 저녁 회차가 이어받는다."""
    from app.dagster import definitions as dag

    async def stops_after_midnight(*_args, **_kwargs):
        clock.value += timedelta(hours=3)
        raise CollectionIncomplete("lots", 1, 2)

    monkeypatch.setattr(dag, "_settings", lambda: SimpleNamespace(data_go_kr_service_key="private"))
    monkeypatch.setattr(dag, "_run_mobility", stops_after_midnight)
    for started, succeeds in ((datetime(2027, 1, 8, 14, tzinfo=UTC), True), (datetime(2027, 1, 9, 10, 20, tzinfo=UTC), False)):
        clock.value = started
        assert dag.MOBILITY_JOBS["parking-live"].execute_in_process(raise_on_error=False).success is succeeds
