"""수집 화면: 수집 설명, 저장한 주기를 일정에 싣는 것, 주기를 바꾸는 권한과 경계."""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from kortravelcommon.collection_spec import check_collections, locked_reason
from kortravelcommon.dagster_schedule_settings import load_schedule_settings
from kortravelcommon.schedule_settings import stored_cron_problem
from sqlalchemy import delete, insert, select, text

from app.core import ops_console
from app.core.config import Settings
from app.core.ops_bridge import OpsBridge
from app.core.ops_dagster import REPOSITORY, OpsDagster
from app.dagster import definitions as dagster_definitions
from app.main import create_app
from app.models import collection_loads, schedule_settings
from app.services.collection_catalog import ADDRESS_REFRESH, CATALOG

TOKEN = "aDm5-" * 8
PG_URL = os.getenv("TEST_DATABASE_URL", "")
needs_pg = pytest.mark.skipif(not PG_URL.startswith("postgres") or os.getenv("KOR_TRAVEL_TRANSPORT_TEST_DATABASE") != "1",
                             reason="PostgreSQL 운영 콘솔 통합 시험")
REST_AREA, METRO = "rest_area_reference_collection_job_schedule", "kric_timetable_collection_job_schedule"
MENU = "rest_area_menu_recommendations_job_schedule"
#: 소유자가 정한 주기. 기본값이 바뀌면 여기도 소유자의 결정으로 고친다.
OWNER_DECIDED = {
    "general_rail_timetable_collection": "30 2 * * *",
    "fuel_collection": "3,7,14,22,29,33,48 0,1,3,6,7,9,12,13,15,18,19,20,22 * * *", "kric_timetable_collection": "0 * * * *",
    "kric_route_collection": "50 21 12-16 1,4,7,10 *", "ferry_timetable_collection": "15 2-22/4 * * *",
    "maritime_reference_collection": "12 4 */3 * *", "rail_amenity_collection": "20 4 2-8 1,7 *",
    "mobility_parking_live_collection": "20 19 6-9 * *", "mobility_specs_collection": "30 5 * * *",
    # 매시 확인만 한다. 받는 때는 매월 8일과, 상태가 끊긴 날의 한 번이다.
    "mobility_ev_collection": "22 * * * *",
}


def test_catalog_describes_every_schedule() -> None:
    assert check_collections(CATALOG) == []
    # 추천 메뉴는 키를 넣은 코드 서버에만 있다.
    registered = {s.name: s.cron_schedule for s in dagster_definitions.definitions.schedules}
    assert dict(CATALOG.schedules) | registered == dict(CATALOG.schedules)
    assert CATALOG.schedules.keys() - registered.keys() <= {MENU}
    sensors = {s.name: s for s in dagster_definitions.definitions.sensors}
    assert {s.name: sensors[s.sensor].job_name for s in CATALOG.sensors} == {s.name: s.job for s in CATALOG.sensors}


def test_rail_checks_stay_daily_but_collect_on_calendar_intervals() -> None:
    specs = {spec.schedule: spec for spec in CATALOG.specs}
    for name, cron, days in [("rail_reference", "0 3 * * *", 15), ("general_rail_timetable", "30 2 * * *", 3)]:
        spec = specs[f"{name}_collection_job_schedule"]
        assert CATALOG.schedules[spec.schedule] == cron
        assert spec.cadence.mode == "check"
        assert spec.cadence.every == f"{days}일에 한 번"


def test_owner_decided_schedules_are_locked() -> None:
    locked = {spec.schedule: CATALOG.schedules[spec.schedule] for spec in CATALOG.specs
              if locked_reason(spec) == "소유자가 정한 주기"}
    assert locked == {f"{name}_job_schedule": cron for name, cron in OWNER_DECIDED.items()}


@pytest.mark.parametrize("spec", [s for s in CATALOG.specs if locked_reason(s) is None], ids=lambda spec: spec.schedule)
def test_editable_collections_cannot_run_more_often(spec) -> None:
    default = CATALOG.schedules[spec.schedule]

    def problem(cron: str) -> str | None:
        found = stored_cron_problem(spec, cron, default_cron=default)
        return found and found.code

    minute, rest = default.split(" ", 1)
    assert problem(f"{int(minute) + 1} {rest}") is None
    assert problem("5 * * * *") in {"SCHEDULE_LOCKED", "INTERVAL_OUT_OF_RANGE"}
    # 신선도 기준이 간격에 묶여 있어 두 장소 찾기만 간격을 늘린다.
    assert (problem("30 4 * * 1") is None) == ("place_location" in spec.schedule)


def _settings(**values: Any) -> Settings:
    return Settings(_env_file=None, database_url=PG_URL, seed_sample_data=False, enable_scheduler=False,
                    ev_status_poll_enabled=False, ops_telemetry_enabled=True,
                    ops_purge_interval_seconds=0, transport_admin_write_token=TOKEN, **values)


class FakeDagster:
    """다시 읽으면 저장한 주기를 싣는 공유 Dagster."""

    def __init__(self) -> None:
        self.reloads = 0
        self.loaded: dict[str, Any] = {}

    async def send(self, client: OpsDagster, name: str, document: str, variables: dict[str, Any]) -> dict[str, Any]:
        if name == "OpsServerSchedules":
            return {"repositoriesOrError": {"__typename": "RepositoryConnection", "nodes": [{
                "name": REPOSITORY, "location": {"name": client.location}, "schedules": [self.schedule(s) for s in CATALOG.schedules],
            }]}}
        if name == "OpsSensors":
            return {"repositoriesOrError": {"__typename": "RepositoryConnection", "nodes": [{
                "location": {"name": client.location},
                "sensors": [{"name": ADDRESS_REFRESH.sensor, "sensorState": {"status": "RUNNING"}}]}]}}
        if name == "OpsReloadLocation":
            self.reloads += 1
            await asyncio.to_thread(self.load)
            return {"change": {"locationOrLoadError": {"__typename": "RepositoryLocation"}}}
        return {}

    def load(self) -> None:
        saved = load_schedule_settings(dagster_definitions._saved_schedules, CATALOG.specs, is_code_server=lambda: True)
        for name, cron in CATALOG.schedules.items():
            self.loaded[name] = (saved.cron(name, cron), saved.metadata(name))

    def schedule(self, name: str) -> dict[str, Any]:
        if not self.loaded:
            self.load()
        cron, metadata = self.loaded[name]
        return {"name": name, "cronSchedule": cron if isinstance(cron, str) else str(cron), "executionTimezone": "Asia/Seoul",
                "pipelineName": name.removesuffix("_schedule"), "scheduleState": {"status": "RUNNING"},
                "metadataEntries": [{"label": key, "text": value} for key, value in metadata.items()]}


def _database(*statements: Any) -> list[Any]:
    async def run() -> list[Any]:
        engine = ops_console.ops_engine(PG_URL, application_name="transport-collections-test")
        try:
            async with engine.begin() as conn:
                results = [await conn.execute(statement) for statement in statements]
                return list(results[-1]) if results[-1].returns_rows else []
        finally:
            await engine.dispose()
    return asyncio.run(run())


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    clean = [delete(table) for table in (schedule_settings, *collection_loads)]
    _database(*clean)
    fake = FakeDagster()

    async def send(client, name, document, variables, **_limits):
        return await fake.send(client, name, document, variables)

    dagster_definitions._sync_engine.cache_clear()
    monkeypatch.setattr(dagster_definitions, "get_settings", _settings)
    monkeypatch.setattr(OpsDagster, "_send", send)
    with TestClient(create_app(_settings())) as found:
        yield SimpleNamespace(http=found, dagster=fake)
    dagster_definitions._sync_engine.cache_clear()
    _database(*clean)


def _headers(roles: str) -> dict[str, str]:
    return {"X-Transport-Admin-Token": TOKEN, "X-Transport-Admin-Actor": "0" * 64,
            "X-Transport-Admin-Actor-Name": "%EA%B4%80%EB%A6%AC%EC%9E%90", "X-Transport-Admin-Roles": roles}


def _change(client, schedule: str, *, roles: str = "admin", action: str = "schedule.set_cron", **params: Any):
    return client.http.post("/v1/ops/actions", headers={**_headers(roles), "Idempotency-Key": str(uuid4())}, json={
        "action": action, "target": {"kind": "schedule", "id": schedule}, "reason": "다른 작업과 겹쳐 옮깁니다", "params": params})


@needs_pg
def test_admin_moves_a_collection_and_puts_it_back(client) -> None:
    default = CATALOG.schedules[REST_AREA]
    moved = _change(client, REST_AREA, cron="40 4 * * *", expected_revision=0, expected_cron=default)
    assert moved.status_code == 200, moved.text
    assert moved.json()["data"]["effect"] | {"applied": True, "after_cron": "40 4 * * *"} == moved.json()["data"]["effect"]
    assert client.dagster.reloads == 1

    detail = client.http.get(f"/v1/ops/collections/{REST_AREA}", headers=_headers("viewer")).json()["data"]
    assert detail["collection"]["current"]["cron"] == "40 4 * * *" and detail["collection"]["applied"] is True
    assert detail["collection"]["allowed_actions"] == []
    assert detail["changes"][0]["reason"] == "다른 작업과 겹쳐 옮깁니다"
    assert detail["changes"][0]["actor"] == "관리자"
    assert detail["about"]["source"] == "한국도로공사"

    stale = _change(client, REST_AREA, cron="40 5 * * *", expected_revision=0, expected_cron=default)
    assert (stale.status_code, stale.json()["code"]) == (409, "REVISION_CONFLICT")
    back = _change(client, REST_AREA, action="schedule.clear_cron", expected_revision=1, expected_cron="40 4 * * *")
    assert back.status_code == 200 and client.dagster.loaded[REST_AREA][0] == default
    [row] = _database(select(schedule_settings.c.cron, schedule_settings.c.revision, schedule_settings.c.applied_revision))
    assert tuple(row) == (None, 2, 2)


@needs_pg
def test_what_cannot_change_stays_closed_without_the_screen(client) -> None:
    default = CATALOG.schedules[REST_AREA]
    change = {"cron": "40 4 * * *", "expected_revision": 0, "expected_cron": default}
    assert _change(client, REST_AREA, roles="operator", **change).status_code == 403
    assert _change(client, REST_AREA, roles="viewer", **change).status_code == 403
    more = _change(client, REST_AREA, **{**change, "cron": "40 */4 * * *"})
    assert (more.status_code, more.json()["code"]) == (409, "SCHEDULE_LOCKED")
    metro = _change(client, METRO, **{**change, "expected_cron": CATALOG.schedules[METRO]})
    assert (metro.status_code, metro.json()["code"]) == (409, "SCHEDULE_LOCKED")
    assert _change(client, REST_AREA, cron="40 4 * * *").json()["code"] == "BAD_PARAMS"
    assert _change(client, "transport_worker_recovery", **change).status_code == 404
    assert _database(select(schedule_settings)) == [] and client.dagster.reloads == 0
    assert client.http.get("/v1/ops/collections").status_code == 404


@needs_pg
def test_address_refresh_is_listed_but_cannot_be_moved(client) -> None:
    listed = client.http.get("/v1/ops/collections", headers=_headers("viewer")).json()["data"]["items"]
    [item] = [item for item in listed if item["targets"] is not None]
    assert (item["schedule"], item["enabled"], item["next_run_at"]) == ("address_refresh", True, None)
    # 키가 없는 서버는 스스로 확인하는 곳이 없다.
    assert (item["targets"]["count"], item["targets"]["due"]) == (0, 0)
    moved = _change(client, "address_refresh", cron="0 3 * * *", expected_revision=0, expected_cron="0 3 * * *")
    assert moved.status_code == 404 and _database(select(schedule_settings)) == []


@needs_pg
def test_charger_status_is_listed_with_its_runs(client, monkeypatch) -> None:
    """API 안에서 도는 수집도 목록과 상세, 시간표에 보인다. 늘어난 간격과 하루 호출 수는 DB에서 읽는다."""
    tables = ("ev_status_runs", "ev_status_feed", "ev_daily_budget")
    clean = [text(f"DELETE FROM {name}") for name in tables]
    _database(
        *clean,
        text("INSERT INTO ev_status_feed (id, last_round_at, due_at) VALUES (1, now() - interval '2 minutes', now() + interval '4 minutes')"),
        text("INSERT INTO ev_daily_budget (day, calls) VALUES ((now() AT TIME ZONE 'Asia/Seoul')::date, 321)"),
        text("INSERT INTO ev_status_runs (started_at, finished_at, outcome, calls, error) VALUES"
             " (now() - interval '9 minutes', now() - interval '8 minutes', 'failed', 1, 'ReadTimeout'),"
             " (now() - interval '2 minutes', now() - interval '1 minute', 'ok', 3, NULL)"))
    try:
        # 응답 속도와 별개로 DB에서 읽은 값을 검증한다. 이 시험에서만 조회 완료까지 기다릴 시간을 준다.
        monkeypatch.setattr("kortravelcommon.ops.collection_console._ANSWER_SECONDS", 10)
        listed = client.http.get("/v1/ops/collections", headers=_headers("viewer")).json()["data"]["items"]
        [item] = [item for item in listed if item["schedule"] == "ev_status"]
        assert not item["overlap_pending"]
        assert (item["enabled"], item["next_run_at"]) == (False, None)  # 켜지 않은 서버
        assert item["loop"]["interval_seconds"] == 360
        detail = client.http.get("/v1/ops/collections/ev_status", headers=_headers("viewer"))
        assert detail.status_code == 200 and "ReadTimeout" not in detail.text
        body = detail.json()["data"]
        assert (body["collection"]["loop"]["calls_today"], body["collection"]["loop"]["calls_limit"]) == (321, 840)
        assert [run["result"] for run in body["loop_runs"]] == ["success", "failure"]
        day = client.http.get("/v1/ops/collections/timeline", headers=_headers("viewer")).json()["data"]
        assert [row["schedule"] for row in day["loops"]] == ["ev_status", "airport_departure"]
    finally:
        _database(*clean)


@needs_pg
def test_collections_are_read_before_the_first_screen(monkeypatch) -> None:
    """API가 뜰 때 미리 읽는다. Dagster가 답하지 않아도 뜨는 것을 막지 않고, 끝날 때 남지 않는다."""
    asked = []

    async def send(_client, name, *_args, **_limits):
        asked.append(name)
        await asyncio.sleep(60)

    monkeypatch.setattr(OpsDagster, "_send", send)
    with TestClient(create_app(_settings())) as found:
        assert found.get("/health").status_code == 200
        for _ in range(50):
            if asked:
                break
            time.sleep(0.05)
        assert "OpsServerSchedules" in asked


@needs_pg
def test_old_load_records_are_deleted(client) -> None:
    loads = collection_loads[0]
    numbers = {column.name: 0 for column in loads.columns if column.name not in ("run_id", "job_name", "started_at", "sampled_at", "finished")}
    rows = [{"run_id": name, "job_name": "rest_area_reference_collection_job", "finished": True, **numbers,
             "started_at": text(f"now() - interval '{days} days'"), "sampled_at": text("now()")} for name, days in (("old", 91), ("new", 1))]
    _database(*(insert(loads).values(**row) for row in rows))

    async def purge() -> int:
        engine = ops_console.ops_engine(PG_URL, application_name="transport-collections-test")
        try:
            return await ops_console._purge_loads(engine, 100)
        finally:
            await engine.dispose()

    assert asyncio.run(purge()) == 1
    assert [row.run_id for row in _database(select(loads.c.run_id))] == ["new"]


async def test_bridge_checks_saved_schedules_once_a_minute_and_survives_failure() -> None:
    reconcile = AsyncMock(side_effect=RuntimeError("http://내부주소"))
    engine = ops_console.ops_engine("postgresql+asyncpg://u:p@db.invalid/x", application_name="test")
    bridge = OpsBridge(Settings(_env_file=None), engine=engine, hub=Mock(), reconcile=reconcile)
    try:
        await bridge._reconcile_schedules()
        await bridge._reconcile_schedules()
        assert reconcile.await_count == 1
        bridge._next_reconcile = 0.0
        await bridge._reconcile_schedules()
        assert reconcile.await_count == 2
    finally:
        await bridge.stop()
        await engine.dispose()
