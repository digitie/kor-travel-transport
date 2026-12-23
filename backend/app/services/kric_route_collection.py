"""KRIC 도시철도 노선별 역 순서(`trainUseInfo/subwayRouteInfo`)를 3개월에 한 번 저장하고 이웃 역을 확인한다.

새 노선이 개통하면 관리 화면에서 직접 실행해 바로 받는다.

시간표 수집과 같은 잠금·호출 간격·호출 상한을 써서 KRIC 동시 호출을 하나로 유지한다. 이용 승인은 서비스마다 따로라서
이 서비스의 인증·한도 오류는 이 수집만 쉬게 한다(시간표 수집은 자기 실행 기록만 본다). 한 노선의 자료 문제는 그 노선의
실패일 뿐이고, 모든 노선에 같은 문제(인증·한도·서버 장애)에서만 멈춘다.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from kric import KricAuthError, KricClient, KricNetworkError, KricNoDataError, KricRateLimitError, KricServerError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.time_utils import month_window_start, now_utc
from app.models import CollectionRun, KricRouteSnapshot, KricStationCode, RawApiResponse
from app.services.kric_collection import aware, kric_lease
from app.services.kric_route_verification import metro_area, verified_stops, verify_saved_routes
from app.services.schema_drift import (
    SOURCE_SCHEMA_DRIFT, SourceSchemaDriftError, classified_error_name, is_schema_drift_error, provider_secrets, run_error_message,
)

logger = logging.getLogger(__name__)

TRIGGER = "dagster_kric_routes"
SOURCE = "kric_subway_route"
ENDPOINT = "trainUseInfo/subwayRouteInfo"
#: 노선 순서를 새로 받는 기간(소유자 결정 2026-12-23: 3개월에 한 번). 분기 첫 달의 이 날짜에 날마다 돌고, 받은 노선은 그 분기에 다시
#: 부르지 않는다. 편의시설 파일(1월·7월 2~8일)과 겹치지 않는다.
WINDOW_MONTHS, WINDOW_DAYS = (1, 4, 7, 10), range(12, 17)
#: 한 분기를 통째로 받지 못하면 오래된 자료다. 정상일 때 가장 긴 간격은 96일이다(기간 첫날에 받고 다음 분기 기간의 마지막 날에 받는 경우).
STALE_AFTER = timedelta(days=100)
#: 실패한 노선을 다시 부르기까지의 최소 간격. 실행 시각이 흔들려도 다음 날 부르도록 24시간보다 짧다.
RETRY_AFTER = timedelta(hours=20)
SOURCE_WIDE_ERRORS = (KricAuthError, KricRateLimitError)
#: 서버 장애가 이만큼 이어지면 이번 실행을 멈춘다.
MAX_CONSECUTIVE_OUTAGES = 3
#: 라이브러리가 서버 장애와 한 노선의 이상한 본문을 같은 예외로 올려 문구로 가린다. 문구가 바뀌면 멈추지 않고 나머지를 부를 뿐이다.
_OUTAGE_MESSAGES = ("KRIC request failed", "KRIC response is not JSON")
LEASE_BUSY = "another KRIC batch is active"


def _is_outage(exc: Exception) -> bool:
    return isinstance(exc, KricNetworkError) or str(exc).startswith(_OUTAGE_MESSAGES)


class KricRouteCollectionService:
    def __init__(
        self, settings: Settings, *, client_factory: Callable[..., Any] = KricClient,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings, self.client_factory, self.sleep = settings, client_factory, sleep

    async def collect(self, session: AsyncSession, *, manual: bool = False) -> dict[str, Any]:
        """`manual`이면 기간과 관계없이 모든 노선을 지금 받는다(관리 화면의 직접 실행)."""
        if not self.settings.kric_timetable_collection_enabled or not self.settings.kric_service_key:
            return {"status": "skipped", "reason": "KRIC collection is disabled or unconfigured"}
        async with kric_lease(session) as acquired:
            if not acquired:
                # 시간표 수집이 길어져 건너뛴 날을 실행 기록에서 볼 수 있게 남긴다. 다음 실행이 이어서 부른다.
                now = now_utc()
                session.add(CollectionRun(started_at=now, finished_at=now, status="skipped", trigger=TRIGGER,
                                          error_message=LEASE_BUSY))
                await session.commit()
                logger.warning("KRIC 노선 수집을 건너뛰었습니다: 시간표 수집이 아직 돌고 있습니다.")
                return {"status": "skipped", "reason": LEASE_BUSY}
            result = await self._collect_due(session, manual)
            return {**result, **await verify_saved_routes(session)}

    async def _collect_due(self, session: AsyncSession, manual: bool) -> dict[str, Any]:
        latest = await session.scalar(
            select(CollectionRun).where(CollectionRun.trigger == TRIGGER, CollectionRun.status != "skipped")
            .order_by(CollectionRun.started_at.desc()).limit(1))
        if (not manual and latest and now_utc() - aware(latest.started_at) < RETRY_AFTER
                and latest.error_message in {error.__name__ for error in SOURCE_WIDE_ERRORS}):
            return {"status": "skipped", "reason": "KRIC route retry interval has not elapsed"}
        due = await self._due(session, manual)
        if not due:
            return {"status": "skipped", "reason": "no KRIC route is due"}
        return await self._collect(session, due)

    async def _due(self, session: AsyncSession, manual: bool) -> list[tuple[str, str]]:
        """부를 (권역, 노선). 부른 적 없는 노선부터, 그다음 시도한 지 오래된 순서다. 계속 실패하는 노선은 뒤로 밀려 남을 막지 않는다."""
        now = now_utc()
        start = month_window_start(now, WINDOW_MONTHS, WINDOW_DAYS)
        if start is None and not manual:
            return []
        lines = {(metro_area(operator, line), line) for operator, line in (await session.execute(
            select(KricStationCode.operator_code, KricStationCode.line_code)
            .where(KricStationCode.active.is_(True)).distinct())).all()}
        saved = {(row.area_code, row.line_code): row for row in (await session.execute(select(
            KricRouteSnapshot.area_code, KricRouteSnapshot.line_code, KricRouteSnapshot.attempted_at,
            KricRouteSnapshot.collected_at))).all()}
        due = []
        for key in lines:
            row = saved.get(key)
            if row is not None and start is not None and not manual:
                # 이번 기간에 받은 노선은 건너뛴다. 받지 못했거나 자료 없음인 노선은 기간이 끝날 때까지 다음 날 다시 본다.
                received = row.collected_at is not None and aware(row.collected_at) >= start
                if received or now - aware(row.attempted_at) < RETRY_AFTER:
                    continue
            due.append((aware(row.attempted_at).timestamp() if row is not None else 0.0, key))
        return [key for *_, key in sorted(due)]

    async def _collect(self, session: AsyncSession, due: list[tuple[str, str]]) -> dict[str, Any]:
        run = CollectionRun(started_at=now_utc(), status="running", trigger=TRIGGER)
        session.add(run)
        await session.commit()
        run_id, secrets = run.id, provider_secrets(self.settings)
        counts = dict.fromkeys(("stored", "no_data", "error"), 0)
        attempted = outages = 0
        drift = None
        try:
            async with self.client_factory(self.settings.kric_service_key,
                                           timeout=self.settings.api_timeout_seconds) as client:
                for area, line in due[:self.settings.kric_timetable_max_calls]:
                    if attempted:
                        await self.sleep(self.settings.kric_timetable_request_interval_seconds)
                    attempted += 1
                    row = await session.get(KricRouteSnapshot, (area, line))
                    if row is None:
                        row = KricRouteSnapshot(area_code=area, line_code=line)
                        session.add(row)
                    row.attempted_at, row.outcome = now_utc(), "pending"
                    await session.commit()  # 강제 종료 때도 같은 노선을 바로 다시 부르지 않는다.
                    receipt = {"collection_run_id": run_id, "source": SOURCE, "endpoint": ENDPOINT,
                               "request_params_json": {"area_code": area, "line_code": line}}
                    try:
                        stops = await client.get_subway_route_info(metro_area_code=area, line_code=line)
                        if any((stop.metro_area_code, stop.line_code) != (area, line) for stop in stops):
                            raise KricServerError("KRIC route response identity does not match the request")
                        if not stops:
                            raise KricNoDataError("KRIC route response is empty")
                        # 라이브러리는 이 필드가 사라져도 경고만 한다. 이름 없는 순서로 정상본을 덮지 않는다.
                        if not any(stop.station_name for stop in stops):
                            raise SourceSchemaDriftError("kric", ENDPOINT, {"station_name": ("stinNm",)}, ())
                    except KricNoDataError:
                        # 빈 응답으로 마지막 정상 저장본을 지우지 않는다.
                        row.outcome, outages = "no_data", 0
                        session.add(RawApiResponse(**receipt, status_code=200, received_at=now_utc(),
                                                   parse_status="no_data", body_text='{"resultCode":"03"}'))
                    except Exception as exc:
                        changed = run_error_message(exc, secrets=secrets) if is_schema_drift_error(exc) else None
                        if changed is None and not isinstance(exc, (KricNetworkError, KricServerError)):
                            raise
                        drift = drift or changed
                        row.outcome, outages = "error", outages + 1 if _is_outage(exc) else 0
                        session.add(RawApiResponse(
                            **receipt, status_code=0, received_at=now_utc(),
                            parse_status="schema_drift" if changed else "error", parse_error=changed or type(exc).__name__,
                            body_text=json.dumps({"error_type": type(exc).__name__})))
                    else:
                        verified = await verified_stops(session, area, line, [{
                            "route_code": stop.route_code, "route_name": stop.route_name,
                            "sequence": stop.station_sequence, "operator_code": stop.rail_operator_code,
                            "station_code": stop.station_code, "station_name": stop.station_name,
                        } for stop in stops])
                        row.outcome, row.collected_at, row.stops_json, outages = "stored", now_utc(), verified, 0
                        session.add(RawApiResponse(**receipt, status_code=200, received_at=now_utc(),
                                                   parse_status="success",
                                                   body_text=json.dumps({"stored_row_count": len(stops)})))
                    counts[row.outcome] += 1
                    await session.commit()
                    if outages >= MAX_CONSECUTIVE_OUTAGES:
                        break
            run.status = ("failed" if counts["error"] and not counts["stored"]
                          else "partial" if counts["error"] else "success")
            run.error_message = drift or (json.dumps({"failed_route_count": counts["error"]}) if counts["error"] else None)
            run.finished_at = now_utc()
            await session.commit()
        except (Exception, asyncio.CancelledError) as exc:
            await session.rollback()
            stored_run = await session.get(CollectionRun, run_id)
            if stored_run is not None:
                stored_run.status, stored_run.finished_at = "failed", now_utc()
                stored_run.error_message = (classified_error_name(exc, SOURCE_WIDE_ERRORS)
                                            or run_error_message(exc, secrets=secrets))
                await session.commit()
            if isinstance(exc, asyncio.CancelledError):
                raise asyncio.CancelledError() from None
            # 제공기관 URL·인증키가 든 예외 원문을 traceback에 남기지 않는다.
            raise RuntimeError(f"KRIC route collection failed: {type(exc).__name__}") from None
        return {"status": run.status, "run_id": run_id, "stored_route_count": counts["stored"],
                "no_data_route_count": counts["no_data"], "failed_route_count": counts["error"],
                "attempted_route_count": attempted, "deferred_route_count": len(due) - attempted,
                **({"error_code": SOURCE_SCHEMA_DRIFT} if drift else {})}


def route_age_stale(collected_at: datetime, now: datetime) -> bool:
    return now - aware(collected_at) > STALE_AFTER
