"""KRIC 도시철도 노선별 역 순서(`trainUseInfo/subwayRouteInfo`)를 주 1회 저장하고 이웃 역을 확인한다.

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
from app.core.time_utils import now_utc
from app.models import CollectionRun, KricRouteSnapshot, KricStationCode, KricTimetableSnapshot, RawApiResponse
from app.services.kric_collection import aware, kric_lease
from app.services.kric_route_neighbors import TrainStops, outdated_reviews, verify_neighbors
from app.services.schema_drift import (
    SOURCE_SCHEMA_DRIFT, SourceSchemaDriftError, classified_error_name, is_schema_drift_error, provider_secrets, run_error_message,
)

logger = logging.getLogger(__name__)

TRIGGER = "dagster_kric_routes"
SOURCE = "kric_subway_route"
ENDPOINT = "trainUseInfo/subwayRouteInfo"
#: 정상 저장본을 다시 받는 간격. 노선 순서는 개통·연장 때만 바뀐다. 노선마다 시도 시각이 조금씩 늦고 실행 시각도 흔들려서
#: 7일보다 짧게 잡는다. 꼭 7일이면 일주일 뒤 첫 노선만 부르고 나머지는 다음 날로 밀린다.
REFRESH_AFTER = timedelta(days=6, hours=20)
#: 매주 받는 자료를 두 번 연속 받지 못하면 오래된 자료다.
STALE_AFTER = timedelta(days=14)
#: 실패한 노선을 다시 부르기까지의 최소 간격. 같은 이유로 24시간보다 짧다.
RETRY_AFTER = timedelta(hours=20)
SOURCE_WIDE_ERRORS = (KricAuthError, KricRateLimitError)
#: 서버 장애가 이만큼 이어지면 이번 실행을 멈춘다.
MAX_CONSECUTIVE_OUTAGES = 3
#: 라이브러리가 서버 장애와 한 노선의 이상한 본문을 같은 예외로 올려 문구로 가린다. 문구가 바뀌면 멈추지 않고 나머지를 부를 뿐이다.
_OUTAGE_MESSAGES = ("KRIC request failed", "KRIC response is not JSON")
LEASE_BUSY = "another KRIC batch is active"
#: KRIC 권역 코드(01 수도권, 02 부산, 03 대구, 04 광주, 05 대전). 코드 파일에는 권역이 없어 운영기관으로 정한다.
OPERATOR_AREAS = {"BS": "02", "BG": "02", "DG": "03", "GJ": "04", "DJ": "05"}
#: 한국철도공사(KR) 노선 가운데 수도권이 아닌 것: 동해선, 대경선.
KORAIL_LINE_AREAS = {"K6": "02", "K7": "03"}


def metro_area(operator_code: str, line_code: str) -> str:
    if operator_code == "KR":
        return KORAIL_LINE_AREAS.get(line_code, "01")
    return OPERATOR_AREAS.get(operator_code, "01")


def _is_outage(exc: Exception) -> bool:
    return isinstance(exc, KricNetworkError) or str(exc).startswith(_OUTAGE_MESSAGES)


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
                # 시간표 수집이 길어져 건너뛴 날을 실행 기록에서 볼 수 있게 남긴다. 다음 실행이 이어서 부른다.
                now = now_utc()
                session.add(CollectionRun(started_at=now, finished_at=now, status="skipped", trigger=TRIGGER,
                                          error_message=LEASE_BUSY))
                await session.commit()
                logger.warning("KRIC 노선 수집을 건너뛰었습니다: 시간표 수집이 아직 돌고 있습니다.")
                return {"status": "skipped", "reason": LEASE_BUSY}
            result = await self._collect_due(session)
            return {**result, **await self._verify_saved(session)}

    async def _collect_due(self, session: AsyncSession) -> dict[str, Any]:
        latest = await session.scalar(
            select(CollectionRun).where(CollectionRun.trigger == TRIGGER, CollectionRun.status != "skipped")
            .order_by(CollectionRun.started_at.desc()).limit(1))
        if (latest and now_utc() - aware(latest.started_at) < RETRY_AFTER
                and latest.error_message in {error.__name__ for error in SOURCE_WIDE_ERRORS}):
            return {"status": "skipped", "reason": "KRIC route retry interval has not elapsed"}
        due = await self._due(session)
        if not due:
            return {"status": "skipped", "reason": "no KRIC route is due"}
        return await self._collect(session, due)

    async def _verified(self, session: AsyncSession, area: str, line: str, stops: list[dict[str, Any]],
                        ) -> list[dict[str, Any]]:
        """저장된 시간표로 이웃 역을 확인한다. 시간표는 역마다 읽어 한 노선의 정차 시각만 메모리에 둔다."""
        stations = [(row.id, row.operator_code, row.station_code, row.station_name) for row in (await session.execute(
            select(KricStationCode.id, KricStationCode.operator_code, KricStationCode.station_code,
                   KricStationCode.station_name)
            .where(KricStationCode.active.is_(True), KricStationCode.line_code == line))).all()
            if metro_area(row.operator_code, line) == area]
        trains = TrainStops()
        for station_id, *_ in stations:
            for day, items in (await session.execute(
                    select(KricTimetableSnapshot.day_code, KricTimetableSnapshot.items_json)
                    .where(KricTimetableSnapshot.station_id == station_id))).all():
                trains.add(station_id, day, items or [])
        return verify_neighbors((area, line), stops, stations, trains)

    async def _verify_saved(self, session: AsyncSession) -> dict[str, Any]:
        """시간표는 노선 순서보다 자주 바뀌므로 노선을 부르지 않은 날에도 저장본의 이웃을 다시 확인한다."""
        verified = total = 0
        outdated: list[str] = []
        for area, line in (await session.execute(
                select(KricRouteSnapshot.area_code, KricRouteSnapshot.line_code)
                .where(KricRouteSnapshot.collected_at.is_not(None))
                .order_by(KricRouteSnapshot.area_code, KricRouteSnapshot.line_code))).all():
            row = await session.get(KricRouteSnapshot, (area, line))
            stops = await self._verified(session, area, line, row.stops_json)
            if outdated_reviews((area, line), stops):
                outdated.append(f"{area}:{line}")
            if stops != row.stops_json:
                row.stops_json = stops
            await session.commit()
            verified, total = verified + sum(stop["next_verified"] for stop in stops), total + len(stops)
        if outdated:
            logger.warning("역 목록이 바뀌어 직접 확인한 앞뒤 역을 쓰지 않는 노선: %s", ", ".join(outdated))
        return {"verified_neighbor_count": verified, "route_stop_count": total, "outdated_review_routes": outdated}

    async def _due(self, session: AsyncSession) -> list[tuple[str, str]]:
        """부를 (권역, 노선). 부른 적 없는 노선부터, 그다음 시도한 지 오래된 순서다. 계속 실패하는 노선은 뒤로 밀려 남을 막지 않는다."""
        lines = {(metro_area(operator, line), line) for operator, line in (await session.execute(
            select(KricStationCode.operator_code, KricStationCode.line_code)
            .where(KricStationCode.active.is_(True)).distinct())).all()}
        saved = {(row.area_code, row.line_code): row for row in (await session.execute(select(
            KricRouteSnapshot.area_code, KricRouteSnapshot.line_code, KricRouteSnapshot.attempted_at,
            KricRouteSnapshot.outcome))).all()}
        now, due = now_utc(), []
        for key in lines:
            row = saved.get(key)
            if row is not None:
                # 저장했거나 원천이 자료 없음이라고 답한 노선은 일주일 뒤, 실패한 노선은 다음 날 다시 본다.
                wait = REFRESH_AFTER if row.outcome in {"stored", "no_data"} else RETRY_AFTER
                if now - aware(row.attempted_at) < wait:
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
                        verified = await self._verified(session, area, line, [{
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
