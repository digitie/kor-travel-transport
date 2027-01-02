"""신규 교통 스냅샷의 실제 Dagster 등록, 예약, op 실행 경계."""

import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from dagster import DagsterInstance, DagsterRunStatus, Definitions, build_schedule_context
from dagster._utils.schedules import schedule_execution_time_iterator

from app.dagster import definitions as dag
from app.mobility import Dataset
from app.services.transport_collection import fuel_regular_at
from test_common_recovery_adoption import origin

MONTHLY = ("parking", "parking-live", "shelters", "ev", "ferry")
DAILY = {"forecast": (7, 0), "specs": (5, 30)}
SUPPLEMENT = {"airport-bus": 10, "park-parking": 11, "ferry-stops": 12, "ferry-monthly": 13, "small-ferry": 14,
              "ferry-license": 15, "ferry-facility": 16, "ferry-booking": 17}
KST = ZoneInfo("Asia/Seoul")


def test_mobility_inventory_and_calendar():
    defs = dag.definitions
    Definitions.validate_loadable(defs)
    names = {s.name for s in defs.schedules}
    assert len(defs.jobs) == 38
    assert len(names) == len(defs.schedules) == 35 + int("rest_area_menu_recommendations_job_schedule" in names)
    # 공항 출발 상태는 Dagster가 아니라 API의 반복 작업이 받는다.
    assert set(dag.MOBILITY_JOBS) == set(get_args(Dataset)) - {"airport-departure"} == {
        *MONTHLY, *DAILY, *SUPPLEMENT, "parking-spaces"}
    assert {n for n in names if n.startswith("mobility_")} == {
        job.name + "_schedule" for job in dag.MOBILITY_JOBS.values()
    }
    # Manager는 이 이름들이 STOPPED로 생긴 교체만 받는다. 다른 이름을 더하려면 Manager 허용 목록이 먼저다.
    assert {s.name for s in defs.schedules if s.default_status.name == "STOPPED"} == {
        job.name + "_schedule" for job in dag.MOBILITY_JOBS.values()
    } | {"kric_route_collection_job_schedule", "rail_amenity_collection_job_schedule"}
    for dataset, job in dag.MOBILITY_JOBS.items():
        assert job.name == f"mobility_{dataset.replace('-', '_')}_collection_job"
        # 남은 자리는 유가와 한 번에 하나만 돈다(동시에 도는 묶음은 셋).
        assert job.tags.get("kortraveltransport/run_group") == ("fuel" if dataset == "parking-spaces" else "reference")
        assert job.tags["dagster/max_runtime"] == ("1800" if dataset == "parking-spaces" else str(dag.MAX_RUNTIME_SECONDS))
        assert job.tags["dagster/max_retries"] == "0"
        schedule = defs.get_schedule_def(job.name + "_schedule")
        assert schedule.job.name == job.name
        assert schedule.execution_timezone == "Asia/Seoul"
        assert schedule.default_status.name == "STOPPED"
        start = datetime(2028, 2, 1, tzinfo=KST)
        ticks = schedule_execution_time_iterator(start.timestamp(), schedule.cron_schedule, schedule.execution_timezone)
        if dataset in DAILY:
            assert [next(ticks) for _ in range(29)] == [
                datetime(2028, 2, day, *DAILY[dataset], tzinfo=KST) for day in range(1, 30)]
        elif dataset in SUPPLEMENT:
            assert [next(ticks) for _ in range(2)] == [
                datetime(2028, month, SUPPLEMENT[dataset], 2, 10, tzinfo=KST) for month in (2, 3)]
        elif dataset == "parking-spaces":
            assert [next(ticks) for _ in range(3)] == [
                datetime(2028, 2, 1, *at, tzinfo=KST) for at in ((6, 37), (7, 37), (8, 37))]
        elif dataset == "ev":
            # 매시 확인하고, 실제로 받는 때는 정기 시각과 회복뿐이다(test_mobility의 ev 일정 시험).
            assert [next(ticks) for _ in range(3)] == [datetime(2028, 2, 1, hour, 22, tzinfo=KST) for hour in range(3)]
        else:
            day = 5 + MONTHLY.index(dataset)
            # 이어받는 자료는 며칠 동안 매일 부른다.
            days = {"parking-live": 4, "ferry": 7}.get(dataset, 1)
            # 주차 운영 정보와 여객선은 저녁에 받는다(2026-12-23, 12-24 소유자 승인).
            at = {"parking-live": (19, 20), "ferry": (22, 20)}.get(dataset, (2, 10))
            assert [next(ticks) for _ in range(days * 2)] == [
                datetime(2028, month, day + n, *at, tzinfo=KST) for month in (2, 3) for n in range(days)]


@pytest.mark.parametrize("dataset", sorted(dag.MOBILITY_JOBS))
def test_mobility_op_uses_full_collect_once(monkeypatch, dataset):
    settings = SimpleNamespace(database_url="sqlite+aiosqlite:///:memory:", data_go_kr_service_key="fixture",
                               komsa_daily_call_limit=70, komsa_specs_vessels_per_day=3)
    monkeypatch.setattr(dag, "_base_settings", lambda: settings)
    refresh = Mock(return_value=settings)
    monkeypatch.setattr(dag.provider_keys, "refresh_worker_keys", refresh)
    collect = AsyncMock(return_value=19)
    monkeypatch.setattr(dag.mobility_collection, "collect", collect)
    result = dag.MOBILITY_JOBS[dataset].execute_in_process()
    assert result.output_for_node("collect_mobility_" + dataset.replace("-", "_")) == 19
    assert collect.await_count == 1
    _, actual, key = collect.await_args.args
    assert actual == dataset
    public = dataset in {"parking", "shelters"}
    assert key == (None if public else "fixture")
    assert refresh.call_count == int(not public)
    kwargs = collect.await_args.kwargs.copy()
    if dataset in ("ferry", "specs"):
        assert callable(kwargs.pop("maritime_log").warning)
        assert kwargs.pop("report") == {}
    if dataset in ("ferry", "specs", "ferry-stops", "ferry-monthly"):
        assert kwargs.pop("komsa_daily_limit") == 70
    if dataset == "specs":
        assert kwargs.pop("specs_per_day") == 3
    if dataset in (*SUPPLEMENT, "parking-spaces"):
        assert kwargs.pop("report") == {}
    if dataset == "parking-live":
        assert callable(kwargs.pop("parking_log").warning)
    assert kwargs == {
        "forecast_today": dataset == "forecast", "check_owner": dag.ensure_collection_owner_active,
    }


@pytest.mark.parametrize("key", [None, "fixture-private"])
def test_mobility_failures_do_not_expose_provider_details(monkeypatch, capsys, caplog, key):
    settings = SimpleNamespace(database_url="sqlite+aiosqlite:///:memory:", data_go_kr_service_key=key)
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    logger = logging.getLogger("httpx")
    caplog.set_level(logging.INFO, logger="httpx")
    before = list(logger.filters)

    async def fail(*args, **kwargs):
        logger.info("HTTP Request: GET %s", "https://example.invalid/?serviceKey=fixture-private")
        raise RuntimeError("fixture-private")

    collect = AsyncMock(side_effect=fail)
    monkeypatch.setattr(dag.mobility_collection, "collect", collect)
    result = dag.MOBILITY_JOBS["forecast"].execute_in_process(raise_on_error=False)
    assert not result.success
    assert collect.await_count == int(bool(key))
    assert logger.filters == before
    assert "fixture-private" not in str(result.all_events) + str(capsys.readouterr()) + caplog.text


def test_mobility_tick_coalesces_only_the_active_dataset():
    with DagsterInstance.local_temp() as instance:
        context = build_schedule_context(instance=instance)
        job = dag.MOBILITY_JOBS["forecast"]
        schedule = dag.definitions.get_schedule_def(job.name + "_schedule")
        assert len(schedule.evaluate_tick(context).run_requests) == 1
        instance.create_run_for_job(job, status=DagsterRunStatus.STARTED, tags=job.tags,
                                    remote_job_origin=origin(job.name))
        assert schedule.evaluate_tick(context).skip_message
        specs = dag.definitions.get_schedule_def("mobility_specs_collection_job_schedule")
        assert len(specs.evaluate_tick(context).run_requests) == 1


def test_parking_spaces_share_the_fuel_slot_without_delaying_its_regular_rounds():
    job = dag.MOBILITY_JOBS["parking-spaces"]
    group = "kortraveltransport/run_group"
    assert job.tags[group] == dag.fuel_collection_job.tags[group]
    # 같은 때 기다리면 유가가 먼저다.
    assert int(job.tags["dagster/priority"]) < int(dag.fuel_collection_job.tags["dagster/priority"])
    schedule = dag.definitions.get_schedule_def(job.name + "_schedule")
    start = datetime(2027, 1, 2, tzinfo=KST)
    ticks = schedule_execution_time_iterator(start.timestamp(), schedule.cron_schedule, "Asia/Seoul", ascending=True)
    limit = timedelta(seconds=int(job.tags["dagster/max_runtime"]))
    count = 0
    for tick in ticks:
        if tick >= start + timedelta(days=1):
            break
        count += 1
        # 제때 시작한 회차는 상한까지 돌아도 그 사이에 유가 정기 시각이 없다.
        assert fuel_regular_at(tick + limit) == fuel_regular_at(tick), tick
    assert count == 16


def test_only_one_parking_spaces_run_waits_behind_fuel():
    job = dag.MOBILITY_JOBS["parking-spaces"]
    schedule = dag.definitions.get_schedule_def(job.name + "_schedule")
    with DagsterInstance.local_temp() as instance:
        context = build_schedule_context(instance=instance)
        fuel = dag.fuel_collection_job
        instance.create_run_for_job(fuel, status=DagsterRunStatus.STARTED, tags=fuel.tags,
                                    remote_job_origin=origin(fuel.name))
        # 유가가 도는 동안 첫 회차는 줄을 서고, 그 회차가 남아 있는 동안의 시각은 건너뛴다.
        assert len(schedule.evaluate_tick(context).run_requests) == 1
        waiting = instance.create_run_for_job(job, status=DagsterRunStatus.QUEUED, tags=job.tags,
                                              remote_job_origin=origin(job.name))
        assert all(schedule.evaluate_tick(context).skip_message for _ in range(3))
        instance.delete_run(waiting.run_id)
        assert len(schedule.evaluate_tick(context).run_requests) == 1


def test_ev_runs_monthly_or_when_status_broke(monkeypatch):
    schedule = dag.definitions.get_schedule_def("mobility_ev_collection_job_schedule")
    due = AsyncMock(return_value=False)
    monkeypatch.setattr(dag, "_ev_recovery_due", due)

    def tick(day, hour, late=0):
        at = datetime(2028, 2, day, hour, 22, tzinfo=KST)
        monkeypatch.setattr(dag, "now_utc", lambda: (at + timedelta(minutes=late)).astimezone(ZoneInfo("UTC")))
        with DagsterInstance.local_temp() as instance:
            result = schedule.evaluate_tick(build_schedule_context(instance=instance, scheduled_execution_time=at))
        return len(result.run_requests or [])

    assert tick(8, 2) == 1 and due.await_count == 0
    assert [tick(8, 3), tick(9, 2)] == [0, 0] and due.await_count == 2
    due.return_value = True
    assert tick(9, 3) == 1
    # 오래 밀린 확인으로 오늘의 한 번을 쓰지 않는다.
    assert tick(9, 4, late=600) == 0 and due.await_count == 3
    due.side_effect = OSError("postgresql://user:secret@db")
    with pytest.raises(Exception, match="should_execute") as caught:
        tick(9, 5)
    # Dagster가 감싼 안쪽 오류까지 접속 주소를 남기지 않는다.
    assert str(caught.value.__cause__) == "충전기 상태를 확인하지 못했습니다: OSError"


@pytest.mark.parametrize("terminal", [True, False])
async def test_deferred_fetch_cannot_overwrite_replacement(client, monkeypatch, terminal):
    import asyncio

    from sqlalchemy import select

    from app.core.time_utils import serialize_utc
    from app.dagster.recovery import CollectionLeaseLost, collection_owner
    from app.models import MobilityRecord

    started, resume = asyncio.Event(), asyncio.Event()
    source = dag.mobility_collection
    first = datetime(2026, 12, 21, 2, 10, tzinfo=KST).astimezone(ZoneInfo("UTC"))
    second = first.replace(minute=11)
    monkeypatch.setattr(source, "now_utc", Mock(side_effect=[first, second]))

    async def delayed(_client, _live, at):
        if at == first:
            started.set()
            await resume.wait()
            return [{"name": "A"}]
        return [{"name": "B"}]

    monkeypatch.setattr(source, "lots", delayed)
    factory = client.app.state.session_factory
    job = dag.MOBILITY_JOBS["parking"]
    with DagsterInstance.local_temp() as instance:
        run = instance.create_run_for_job(job, status=DagsterRunStatus.STARTED, tags=job.tags,
                                          remote_job_origin=origin(job.name))
        with collection_owner(run.run_id, instance):
            old = asyncio.create_task(dag._run_mobility("parking", client.app.state.settings, None))
        try:
            await asyncio.wait_for(started.wait(), 10)
            if terminal:
                instance.report_run_failed(run)
            # CLI와 정기 실행이 같은 DB 세대를 읽고 쓴다.
            assert await source.collect(factory, "parking") == 1
        finally:
            resume.set()
        with pytest.raises(CollectionLeaseLost if terminal else ValueError,
                           match="종료된" if terminal else "최근 세대"):
            await old
    async with factory() as session:
        stmt = select(MobilityRecord).where(MobilityRecord.dataset == "parking")
        row, = list(await session.scalars(stmt))
        assert row.payload == {"name": "B"}
        assert serialize_utc(row.collected_at) == second


async def test_owner_terminated_during_insert_rolls_back(client, monkeypatch):
    from sqlalchemy import select

    from app.dagster.recovery import CollectionLeaseLost, collection_owner
    from app.models import MobilityRecord

    source = dag.mobility_collection
    monkeypatch.setattr(source, "lots", AsyncMock(return_value=[{"name": "A"}]))
    with DagsterInstance.local_temp() as instance:
        job = dag.MOBILITY_JOBS["parking"]
        run = instance.create_run_for_job(job, status=DagsterRunStatus.STARTED, tags=job.tags,
                                          remote_job_origin=origin(job.name))
        publish = source.publish

        async def terminate_after_insert(*args):
            await publish(*args)
            instance.report_run_failed(run)

        monkeypatch.setattr(source, "publish", terminate_after_insert)
        with collection_owner(run.run_id, instance), pytest.raises(CollectionLeaseLost):
            await dag._run_mobility("parking", client.app.state.settings, None)
    async with client.app.state.session_factory() as session:
        assert await session.scalar(select(MobilityRecord).where(MobilityRecord.dataset == "parking")) is None


@pytest.mark.parametrize(("status", "count"), [(503, 18), (None, 18), (429, 3)])
def test_parking_live_sdk_exhaustion_in_dagster(client, monkeypatch, capsys, caplog, status, count):
    import httpx

    settings = SimpleNamespace(database_url=client.app.state.settings.database_url,
                               data_go_kr_service_key="fixture-private")
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    monkeypatch.setattr(dag.mobility_collection.asyncio, "sleep", AsyncMock())
    calls = []

    async def send(self, request, **kwargs):
        calls.append(request.url)
        if status is None:
            raise httpx.ReadTimeout("fixture-private", request=request)
        return httpx.Response(status, request=request, text="fixture-private")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    result = dag.MOBILITY_JOBS["parking-live"].execute_in_process(raise_on_error=False)
    assert not result.success
    assert len(calls) == count and len(set(calls)) == 1
    output = str(result.all_events) + str(capsys.readouterr()) + caplog.text
    assert "fixture-private" not in output
    assert "stage=facilities page=1 size=100 attempt=1" in output
    reason = "reason=network_exhausted status=-" if status is None else f"reason=http status={status}"
    assert f"{reason} retry=False" in output
    assert (f"{reason} retry=True" in output) == (count == 18)
    assert ("attempt=2" in output) == (count == 18)


def test_missing_application_is_reported_without_a_failure(monkeypatch):
    settings = SimpleNamespace(database_url="sqlite+aiosqlite:///:memory:", data_go_kr_service_key="fixture")
    monkeypatch.setattr(dag, "_settings", lambda: settings)
    monkeypatch.setattr(dag.mobility_collection, "collect", AsyncMock(side_effect=dag.ApplicationRequired("airport-bus")))
    result = dag.MOBILITY_JOBS["airport-bus"].execute_in_process()
    assert result.success and result.output_for_node("collect_mobility_airport_bus") == 0
    metadata = [event.step_output_data.metadata for event in result.all_events if event.event_type_value == "STEP_OUTPUT"]
    assert metadata[0]["skipped"].value == "신청 필요"
