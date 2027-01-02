"""앱별 HTTP 집계와 수집 시점의 DB 상태를 Prometheus text 0.0.4로 제공한다."""

from __future__ import annotations

import asyncio
from functools import partial
from threading import Lock

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from kortravelcommon.ops.resource_router import can_read_resources
from kortravelcommon.provider_keys.metrics import provider_keys_exposition
from kortravelcommon.prometheus_http import (
    HttpObservation,
    escape_label_value,
    instrument_http,
    metric_route,
)
from kortravelcommon.sync_freshness_metrics import collect_scrape_group
from kortravelcommon.web.metrics_auth import bearer_metrics_dependency

from app.core import admin_roles, ops_live
from app.core.config import Settings
from app.core.service_keys import USAGE
from app.dagster.recovery import fuel_freshness_levels
from app.services import airport_departure, ev_status

_PATH = f"{ops_live.OPS_PREFIX}/metrics"
_REQUESTS = "transport_http_requests_total"
_DURATION = "transport_http_request_duration_seconds"


_READ_TIMEOUT_SECONDS = 2.0


async def _fuel_gauges(session_factory, settings: Settings) -> list[str]:
    # 기존 센서와 같은 성공 이력·진행 중 판정과 원천별 기준을 쓴다. 성공 전 원천은 제외한다.
    levels = await fuel_freshness_levels(session_factory)
    lines = ["# TYPE transport_fuel_state_pairs gauge", f"transport_fuel_state_pairs {len(levels)}"]
    for name, values in (
        ("last_success_age_seconds", [item.age_seconds for item in levels]),
        ("warning_threshold_seconds", [int(item.warning_after.total_seconds()) for item in levels]),
        ("critical_threshold_seconds", [int(item.critical_after.total_seconds()) for item in levels]),
        ("last_attempt_failed", [int(item.last_attempt_failed) for item in levels]),
    ):
        metric = f"transport_fuel_{name}"
        lines.append(f"# TYPE {metric} gauge")
        for item, value in zip(levels, values, strict=True):
            lines.append(f'{metric}{{source="{item.source}"}} {value}')
    return lines


async def _ev_status_gauges(session_factory, settings: Settings) -> list[str]:
    # 받기를 켠 곳에서만 나이를 낸다. 값은 DB에서 읽으므로 반복 작업이 멈춰도 나이가 늘어 경보가 울린다.
    lines = ["# TYPE transport_ev_status_enabled gauge", f"transport_ev_status_enabled {int(settings.ev_status_poll_enabled)}"]
    if settings.ev_status_poll_enabled:
        async with session_factory() as session:
            age, calls = await ev_status.freshness(session)
        lines += ["# TYPE transport_ev_status_age_seconds gauge", "# TYPE transport_ev_daily_calls gauge",
                  f"transport_ev_daily_calls {calls}"]
        if age is not None:
            lines.insert(-1, f"transport_ev_status_age_seconds {age}")
    return lines


async def _airport_departure_gauges(session_factory, settings: Settings) -> list[str]:
    # 공항이 쉬는 시간은 나이에 들지 않는다. 그래서 밤에도 경보 기준이 하나다.
    enabled = settings.airport_departure_poll_enabled
    lines = ["# TYPE transport_airport_departure_enabled gauge", f"transport_airport_departure_enabled {int(enabled)}"]
    if enabled:
        async with session_factory() as session:
            ages = await airport_departure.ages(session)
        metric = "transport_airport_departure_age_seconds"
        lines += [f"# TYPE {metric} gauge", *(f'{metric}{{source="{key}"}} {age}' for key, age in ages.items())]
    return lines


_READS = {"fuel_freshness": _fuel_gauges, "ev_status": _ev_status_gauges, "airport_departure": _airport_departure_gauges}


class HttpMetrics:
    def __init__(self) -> None:
        self._lock = Lock()
        self._errors = dict.fromkeys(_READS, 0)
        self._samples: dict[tuple[str, str, int], tuple[int, float]] = {}

    async def collect(self, request: Request, settings: Settings) -> str:
        async def read_group(operation: str) -> list[str]:
            async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
                return await _READS[operation](request.app.state.session_factory, settings)

        def count_error(operation: str) -> None:
            with self._lock:
                self._errors[operation] += 1

        lines = []
        for operation in _READS:
            group = await collect_scrape_group(
                partial(read_group, operation), on_error=partial(count_error, operation)
            )
            if group is not None:
                lines.extend(group)
        lines.append("# TYPE transport_metrics_errors_total counter")
        with self._lock:
            for operation, count in self._errors.items():
                lines.append(f'transport_metrics_errors_total{{operation="{operation}"}} {count}')
        keys = provider_keys_exposition("transport", request.app.state.provider_keys).decode()
        return self.render() + "\n".join(lines) + "\n" + keys + USAGE.exposition().decode()

    async def measure(self, request: Request, call_next) -> Response:
        if request.url.path.rstrip("/") == _PATH:
            return await call_next(request)

        def observe(sample: HttpObservation, _response: Response | None) -> None:
            # 라우팅이 끝난 뒤 템플릿만 읽는다. 경로 값·쿼리·예외 문구는 레이블에 넣지 않는다.
            key = (sample.method, metric_route(request.scope), sample.status_code)
            with self._lock:
                count, seconds = self._samples.get(key, (0, 0.0))
                self._samples[key] = count + 1, seconds + sample.duration_seconds

        return await instrument_http(request.method, lambda: call_next(request), observe)

    def render(self) -> str:
        with self._lock:
            snapshot = self._samples.copy()
        counts = [f"# TYPE {_REQUESTS} counter"]
        durations = [f"# TYPE {_DURATION} summary"]
        for (method, route, status), (count, seconds) in sorted(snapshot.items()):
            route = escape_label_value(route)
            labels = f'{{method="{method}",route="{route}",status="{status}"}}'
            counts.append(f"{_REQUESTS}{labels} {count}")
            durations.append(f"{_DURATION}_count{labels} {count}")
            durations.append(f"{_DURATION}_sum{labels} {seconds}")
        return "\n".join(counts + durations) + "\n"


def install_http_metrics(app: FastAPI, runtime: ops_live.OpsRuntime, *, not_found_detail: str) -> None:
    metrics = HttpMetrics()
    app.middleware("http")(metrics.measure)
    principal = ops_live.principal_dependency(runtime, not_found_detail=not_found_detail)

    settings = runtime.settings
    secret = settings.transport_metrics_token
    token = secret.get_secret_value() if secret else None
    if token in {
        (settings.transport_admin_write_token or "").strip(),
        (settings.transport_service_export_token or "").strip(),
        (settings.transport_service_export_token_next or "").strip(),
        (settings.fuel_refresh_internal_token or "").strip(),
    }:
        token = None
    bearer = bearer_metrics_dependency(token)

    async def authorize(request: Request) -> None:
        if "authorization" in request.headers:
            if (len(request.headers.getlist("authorization")) != 1
                    or ops_live.ADMIN_TOKEN_HEADER in request.headers
                    or admin_roles.ROLES_HEADER in request.headers):
                raise HTTPException(status_code=404, detail=not_found_detail)
            bearer(request)
            return
        caller = await principal(request)
        if not can_read_resources(caller.scopes):
            raise HTTPException(status_code=403, detail="지표 조회 권한이 없습니다.")

    @app.get(_PATH, include_in_schema=False, dependencies=[Depends(authorize)])
    async def scrape(request: Request) -> Response:
        return Response(await metrics.collect(request, settings), media_type="text/plain; version=0.0.4",
                        headers={"Cache-Control": "no-store"})
