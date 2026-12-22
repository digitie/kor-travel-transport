"""KOMSA 하루 한도와 이어받기. 실제 HTTP 전송은 하지 않는다."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from kric import KricRateLimitError
from sqlalchemy import func, select

from app.models import MobilityCheckpoint, MobilityRecord, ProviderDailyCalls
from app.services import mobility_collection as source
from app.services import mobility_progress
from app.services.mobility_progress import CollectionIncomplete, DailyLimitReached, Progress, reserve_call

DAY1 = datetime(2027, 1, 8, 17, 10, tzinfo=UTC)  # KST 1월 9일 02:10
LIMIT = 100
SHIPS = 145


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=DAY1)
    for module in (source, mobility_progress):
        monkeypatch.setattr(module, "now_utc", lambda: now.value)
    return now


@pytest.fixture
def komsa(monkeypatch):
    """선박 145척. API마다 부른 횟수를 세고, `deny`에 든 API는 한도 오류를 낸다."""
    state = SimpleNamespace(calls=Counter(), deny=set(), past_empty=False, today="20270109")

    def ship(i, day):
        return {"psnshp_cd": str(i), "psnshp_nm": f"선박{i}", "rlvt_ymd": day, "sail_tm": "1030", "lcns_seawy_cd": "L",
                "nvg_seawy_cd": "N", "nvg_stts_cd": "01", "oport_cd": "P"}

    async def respond(self, request, **kwargs):
        params, operation = request.url.params, request.url.path.split("/")[-1]
        state.calls[operation] += 1
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        code = "200"
        if operation in state.deny:
            code, rows = "22", []
        elif operation == "get-ferry-route-info-v4":
            rows = [ship(i, params["rlvtYmd"]) for i in range(SHIPS)]
        elif operation == "get-oprt-rt-info-v3":
            rows = [{"lcns_seawy_cd": "L", "nvg_seawy_cd": "N", "nvg_seawy_nm": "항로"}]
        else:
            i = int(params["psnshpNm"].removeprefix("선박"))
            past = params.get("rlvtYmd", state.today) != state.today
            rows = [] if past and state.past_empty else [ship(i, params.get("rlvtYmd"))]
        return httpx.Response(200, request=request, json={"response": {"header": {"resultCode": code}, "body": {
            "items": {"item": rows[(page - 1) * size:page * size]}, "totalCount": len(rows), "pageNo": page}}})

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    return state


async def _count(factory, model):
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model))


async def test_specs_finish_over_two_days_within_the_daily_limit(client, clock, komsa):
    factory = client.app.state.session_factory
    with pytest.raises(CollectionIncomplete) as stopped:
        await source.collect(factory, "specs", "private", komsa_daily_limit=LIMIT)
    assert (stopped.value.stage, stopped.value.done, stopped.value.total) == ("specs", LIMIT, SHIPS)
    assert await _count(factory, MobilityRecord) == 0
    # 같은 날 다시 돌려도 공급자를 더 부르지 않는다.
    before = komsa.calls.copy()
    with pytest.raises(CollectionIncomplete):
        await source.collect(factory, "specs", "private", komsa_daily_limit=LIMIT)
    assert komsa.calls == before and before["get-psnshpspec-v3"] == LIMIT

    clock.value = DAY1 + timedelta(days=1)
    assert await source.collect(factory, "specs", "private", komsa_daily_limit=LIMIT) == SHIPS
    # 운항상태는 첫날 한 번만 읽고, 선박마다 정확히 한 번씩 물었다.
    assert komsa.calls == {"get-ferry-route-info-v4": 2, "get-psnshpspec-v3": SHIPS}
    assert await _count(factory, MobilityCheckpoint) == 0
    async with factory() as session:
        at = await session.scalar(select(MobilityRecord.collected_at).limit(1))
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
        rows = [row.payload for row in await session.scalars(select(MobilityRecord))]
    assert {row["schedule_date"] for row in rows} == {"20270109"}
    assert sum(row["schedule"] is not None for row in rows) == (LIMIT if past_empty else SHIPS)


async def test_provider_denial_keeps_progress_but_no_progress_is_a_failure(client, clock, komsa):
    """한도 오류로 하나도 받지 못한 실행은 이어받는 중으로 숨기지 않고 실패로 남긴다."""
    komsa.deny.add("get-psnshpspec-v3")
    with pytest.raises(KricRateLimitError):
        await source.collect(client.app.state.session_factory, "specs", "private", komsa_daily_limit=LIMIT)
    assert komsa.calls["get-psnshpspec-v3"] == 1


async def test_old_progress_is_discarded(client, clock, komsa):
    factory = client.app.state.session_factory
    with pytest.raises(CollectionIncomplete):
        await source.collect(factory, "ferry", "private", komsa_daily_limit=LIMIT)
    clock.value, komsa.today = DAY1 + timedelta(days=6), "20270115"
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
        await source.collect(factory, "specs", "private", check_owner=revoked)
    assert await _count(factory, MobilityCheckpoint) == 0


def test_dagster_reports_partial_and_skips_a_finished_month(client, clock, komsa, monkeypatch):
    from app.dagster import definitions as dag

    settings = SimpleNamespace(database_url=client.app.state.settings.database_url, data_go_kr_service_key="private",
                               komsa_daily_call_limit=LIMIT)
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    job, tags = dag.MOBILITY_JOBS["specs"], {"dagster/schedule_name": "mobility_specs_collection_job_schedule"}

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
