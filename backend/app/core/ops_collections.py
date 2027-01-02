"""수집 화면. 조회와 주기 저장은 공용 `CollectionConsole`이 하고 여기서는 Transport의 값만 잇는다."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

import httpx
from kortravelcommon.collection_spec import CollectionTargets, LoopState
from kortravelcommon.ops.action_store import ActionStore
from kortravelcommon.ops.collection_console import CollectionConsole
from kortravelcommon.ops.resources import read_available_memory
from kortravelcommon.schedule_apply import ScheduleApplier
from kortravelcommon.schedule_settings import ScheduleSetting, mark_applied, read_settings
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.ops_bridge import TelegramAlertSender
from app.core.ops_dagster import OpsDagster
from app.core.ops_resources import ResourceReader
from app.models import collection_loads, schedule_settings
from app.services import airport_departure, ev_status
from app.services.address_refresh import address_targets
from app.services.collection_catalog import ADDRESS_REFRESH, AIRPORT_DEPARTURE, CATALOG, EV_STATUS

HOST = "odroid"
#: 같은 Dagster를 쓰는 다른 앱의 코드 위치와 화면에 보일 이름.
APP_LABELS = {
    "kor-travel-transport": "Transport",
    "kortravelgeo_dagster.definitions": "Geo",
    "kortravelweather_dagster.definitions": "Weather",
}

_log = logging.getLogger("app.ops_collections")


def build_collections(
    settings: Settings, *, engine: Callable[[], AsyncEngine], dagster: OpsDagster,
    resources: ResourceReader | None, audit: ActionStore | None,
) -> tuple[CollectionConsole, ScheduleApplier]:
    async def read() -> Mapping[str, ScheduleSetting]:
        async with engine().connect() as conn:
            return await conn.run_sync(lambda sync: read_settings(sync, schedule_settings))

    async def mark(schedule: str, revision: int, cron: str) -> None:
        async with engine().begin() as conn:
            await conn.run_sync(lambda sync: mark_applied(
                sync, schedule_settings, schedule=schedule, revision=revision, cron=cron))

    async def alert(location: str) -> None:
        _log.error("저장한 수집 주기를 Dagster에 반영하지 못했습니다: %s", location)
        await TelegramAlertSender(settings).notify(
            f"[{settings.kt_ops_app}] 저장한 수집 주기를 Dagster에 반영하지 못했습니다. 코드 위치 {location}의 상태를 확인하세요.")

    async def memory_history() -> Sequence[tuple[datetime, int]]:
        url = (settings.kt_ops_prometheus_url or "").strip()
        if not url:
            return []
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
            return await read_available_memory(client, url, HOST)

    async def addresses() -> CollectionTargets:
        return await asyncio.to_thread(address_targets, settings)

    async def charger_status() -> LoopState:
        async with AsyncSession(engine()) as session:
            return await ev_status.loop_state(session, settings.ev_status_poll_enabled)

    async def airport_departures() -> LoopState:
        async with AsyncSession(engine()) as session:
            return await airport_departure.loop_state(session, settings.airport_departure_poll_enabled)

    applier = ScheduleApplier(dagster.common, location=dagster.location, read=read, mark=mark, on_failure=alert)
    return CollectionConsole(
        CATALOG, location=dagster.location, graphql=dagster.common, engine=engine, settings_table=schedule_settings,
        load_tables=collection_loads, applier=applier, audit=audit, resources=resources, host=HOST,
        app_labels=APP_LABELS, memory_history=memory_history, targets={ADDRESS_REFRESH.name: addresses},
        loops={EV_STATUS.name: charger_status, AIRPORT_DEPARTURE.name: airport_departures},
    ), applier
