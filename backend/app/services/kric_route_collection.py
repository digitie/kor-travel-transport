"""KRIC 도시철도 노선별 역 순서(`trainUseInfo/subwayRouteInfo`)를 주 1회 저장한다.

시간표 수집과 같은 잠금·호출 간격·호출 상한을 써서 KRIC 동시 호출을 하나로 유지한다. 이용 승인은 서비스마다 따로라서
이 서비스의 인증·한도 오류는 이 수집만 쉬게 한다(시간표 수집은 자기 실행 기록만 본다).
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from kric import KricAuthError, KricClient, KricNetworkError, KricNoDataError, KricRateLimitError, KricServerError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.time_utils import now_utc
from app.models import CollectionRun, KricRouteSnapshot, KricStationCode, RawApiResponse
from app.services.kric_collection import aware, kric_lease
from app.services.schema_drift import (
    SOURCE_SCHEMA_DRIFT, SourceSchemaDriftError, classified_error_name, is_schema_drift_error, mentions_schema_drift, provider_secrets,
    run_error_message,
)

TRIGGER = "dagster_kric_routes"
SOURCE = "kric_subway_route"
ENDPOINT = "trainUseInfo/subwayRouteInfo"
#: 정상 저장본을 다시 받는 주기. 노선 순서는 개통·연장 때만 바뀐다.
REFRESH_AFTER = timedelta(days=7)
#: 같은 노선을 다시 부르기까지의 최소 간격. 매일 같은 시각 실행이 조금 일찍 시작해도 하루를 건너뛰지 않게 24시간보다 짧다.
RETRY_AFTER = timedelta(hours=20)
SOURCE_WIDE_ERRORS = (KricAuthError, KricRateLimitError)
MAX_CONSECUTIVE_FAILURES = 3
#: KRIC 권역 코드(01 수도권, 02 부산, 03 대구, 04 광주, 05 대전). 코드 파일에는 권역이 없어 운영기관으로 정한다.
OPERATOR_AREAS = {"BS": "02", "BG": "02", "DG": "03", "GJ": "04", "DJ": "05"}
#: 한국철도공사(KR) 노선 가운데 수도권이 아닌 것: 동해선, 대경선.
KORAIL_LINE_AREAS = {"K6": "02", "K7": "03"}


def metro_area(operator_code: str, line_code: str) -> str:
    if operator_code == "KR":
        return KORAIL_LINE_AREAS.get(line_code, "01")
    return OPERATOR_AREAS.get(operator_code, "01")


class KricRouteCollectionService:
    def __init__(
        self, settings: Settings, *, client_factory: Callable[..., Any] = KricClient,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings, self.client_factory, self.sleep = settings, client_factory, sleep

    async def collect(self, session: AsyncSession) -> dict[str, Any]:
        if not self.settings.kric_timetable_collection_enabled or not self.settings.kric_service_key:
            return {"status": "skipped", "reason": "KRIC collection is disabled or unconfigured"}
        async with kric_lease(session) as acquired:
            if not acquired:
                return {"status": "skipped", "reason": "another KRIC batch is active"}
            latest = await session.scalar(select(CollectionRun).where(CollectionRun.trigger == TRIGGER)
                                          .order_by(CollectionRun.started_at.desc()).limit(1))
            if (latest and now_utc() - aware(latest.started_at) < RETRY_AFTER
                    and (latest.error_message in {error.__name__ for error in SOURCE_WIDE_ERRORS}
                         or mentions_schema_drift(latest.error_message))):
                return {"status": "skipped", "reason": "KRIC route retry interval has not elapsed"}
            due = await self._due(session)
            if not due:
                return {"status": "skipped", "reason": "no KRIC route is due"}
            return await self._collect(session, due)

    async def _due(self, session: AsyncSession) -> list[tuple[str, str]]:
        """부를 (권역, 노선). 저장본이 없는 노선부터, 그다음 오래된 순서다."""
        lines = {(metro_area(operator, line), line) for operator, line in (await session.execute(
            select(KricStationCode.operator_code, KricStationCode.line_code)
            .where(KricStationCode.active.is_(True)).distinct())).all()}
        saved = {(row.area_code, row.line_code): row for row in (await session.execute(select(
            KricRouteSnapshot.area_code, KricRouteSnapshot.line_code, KricRouteSnapshot.attempted_at,
            KricRouteSnapshot.collected_at, KricRouteSnapshot.outcome))).all()}
        now, due = now_utc(), []
        for key in lines:
            row = saved.get(key)
            if row is not None:
                # 저장했거나 원천이 자료 없음이라고 답한 노선은 7일, 실패한 노선은 다음 날 다시 본다.
                wait = REFRESH_AFTER if row.outcome in {"stored", "no_data"} else RETRY_AFTER
                if now - aware(row.attempted_at) < wait:
                    continue
            collected = row.collected_at if row is not None else None
            due.append((collected is not None, aware(collected).timestamp() if collected else 0.0, key))
        return [key for *_, key in sorted(due)]

    async def _collect(self, session: AsyncSession, due: list[tuple[str, str]]) -> dict[str, Any]:
        run = CollectionRun(started_at=now_utc(), status="running", trigger=TRIGGER)
        session.add(run)
        await session.commit()
        run_id, secrets = run.id, provider_secrets(self.settings)
        counts = dict.fromkeys(("stored", "no_data", "error"), 0)
        attempted = consecutive = 0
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
                        row.outcome, consecutive = "no_data", 0
                        session.add(RawApiResponse(**receipt, status_code=200, received_at=now_utc(),
                                                   parse_status="no_data", body_text='{"resultCode":"03"}'))
                    except Exception as exc:
                        if is_schema_drift_error(exc):
                            drift = run_error_message(exc, secrets=secrets)
                        elif not isinstance(exc, (KricNetworkError, KricServerError)):
                            raise
                        row.outcome, consecutive = "error", consecutive + 1
                        session.add(RawApiResponse(
                            **receipt, status_code=0, received_at=now_utc(),
                            parse_status="schema_drift" if drift else "error", parse_error=drift or type(exc).__name__,
                            body_text=json.dumps({"error_type": type(exc).__name__})))
                    else:
                        row.outcome, row.collected_at, consecutive = "stored", now_utc(), 0
                        row.stops_json = [{
                            "route_code": stop.route_code, "route_name": stop.route_name,
                            "sequence": stop.station_sequence, "operator_code": stop.rail_operator_code,
                            "station_code": stop.station_code, "station_name": stop.station_name,
                        } for stop in stops]
                        session.add(RawApiResponse(**receipt, status_code=200, received_at=now_utc(),
                                                   parse_status="success",
                                                   body_text=json.dumps({"stored_row_count": len(stops)})))
                    counts[row.outcome] += 1
                    await session.commit()
                    # 형식 변경은 모든 노선에 같으므로 바로 멈춘다.
                    if drift or consecutive >= MAX_CONSECUTIVE_FAILURES:
                        break
            run.status = ("failed" if drift or (counts["error"] and not counts["stored"])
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
    """매주 받는 자료를 두 번 연속 받지 못했으면 오래된 자료다."""
    return now - aware(collected_at) > 2 * REFRESH_AFTER
