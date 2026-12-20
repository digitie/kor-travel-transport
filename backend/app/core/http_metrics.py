"""프로세스 내 앱별 HTTP 집계. DB·기본 레지스트리 없이 Prometheus text 0.0.4로 제공한다."""

from __future__ import annotations

from threading import Lock

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from kortravelcommon.ops.resource_router import can_read_resources
from kortravelcommon.prometheus_http import HttpObservation, instrument_http, metric_route

from kortravelcommon.web.metrics_auth import bearer_metrics_dependency

from app.core import admin_roles, ops_live

_PATH = f"{ops_live.OPS_PREFIX}/metrics"
_REQUESTS = "transport_http_requests_total"
_DURATION = "transport_http_request_duration_seconds"


class HttpMetrics:
    def __init__(self) -> None:
        self._lock = Lock()
        self._samples: dict[tuple[str, str, int], tuple[int, float]] = {}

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
            route = route.replace("\\", "\\\\").replace('"', '\\"').replace("\n", r"\n")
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
    def scrape() -> Response:
        return Response(metrics.render(), media_type="text/plain; version=0.0.4", headers={"Cache-Control": "no-store"})
