# SPDX-License-Identifier: GPL-3.0-or-later
"""Transport의 외부 읽기와 로그인 뒤 서버 간 읽기를 분리한다."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta

from fastapi import HTTPException, Request
from kortravelcommon.external_keys.runtime import ApiKeyRejected, PublicApiKeys
from kortravelcommon.external_keys.store import (
    KST,
    public_api_key_tables,
    purge_public_api_key_usage,
)
from kortravelcommon.ops.request_log import route_template
from kortravelcommon.service_tokens import (
    ServiceKey,
    ServiceTokenRejected,
    match_service_token,
)
from kortravelcommon.web.callers import note_caller
from kortravelcommon.web.external_keys import (
    ExternalReadPolicy,
    public_api_key_rejection,
)
from sqlalchemy import MetaData
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import QueryParams

from app.core import service_keys

TABLES = public_api_key_tables(MetaData(), schema="transport_keys")

# 12301의 실제 GET과 교집합이다. 전용 지도, 내부 서비스, 관리 화면의 나머지 조회는 공개하지 않는다.
POLICY = ExternalReadPolicy("transport", frozenset({
    "/v1/transport/collector-status",
    "/v1/transport/providers",
    "/v1/transport/statistics",
    "/v1/transport/parking-lots",
    "/v1/transport/parking-lots/{parking_id}",
    "/v1/transport/highways/traffic",
    "/v1/transport/highways/incidents",
    "/v1/transport/fuel/stations",
    "/v1/transport/fuel/stations/{station_id}/price-history",
    "/v1/transport/fuel/statistics",
    "/v1/transport/fuel/statistics/history",
    "/v1/transport/features/places",
    "/v1/transport/bus/terminals",
    "/v1/transport/bus/connections",
    "/v1/transport/bus/timetable",
    "/v1/transport/rail/timetables",
    "/v1/transport/rail/departures",
    "/v1/transport/rail/stations",
    "/v1/transport/rail/stations/{code_id}/timetable",
    "/v1/transport/rail/general/catalog",
    "/v1/transport/rail/general/stations",
    "/v1/transport/rail/general/timetable",
    "/v1/transport/rail/general/guide",
    "/v1/transport/ports/timetables",
    "/v1/transport/ports/{port_id}/timetable",
}))
_FUEL = frozenset({
    "/v1/transport/features/places",
    "/v1/transport/fuel/stations",
    "/v1/transport/fuel/stations/{station_id}/price-history",
    "/v1/transport/fuel/statistics",
    "/v1/transport/fuel/statistics/history",
    "/v1/transport/fuel/price-distribution",
    "/v1/transport/fuel/area-catalog",
    "/v1/transport/fuel/region-boundary",
})
_EV = frozenset({
    "/v1/transport/ev/stations",
    "/v1/transport/ev/stations/{station_id}",
    "/v1/transport/ev/map",
    "/v1/transport/ev/search",
})
READ_PROOF = "x-transport-read-proof"
_OTHER_AUTH = (
    "authorization", "x-transport-admin-token", "x-kor-travel-transport-admin-proxy-secret",
    "x-kor-travel-transport-service-token",
)


# Google 세션을 확인한 공항 주차 BFF만 사용한다. 원본 이력, 지도, 관리 및 외부 키 권한과 독립적이다.
_PARKING_WEB = {
    ("GET", "/v1/dashboard/bootstrap"): {"airport_code"},
    ("GET", "/v1/admin/collector-status"): set(),
    ("GET", "/v1/dashboard/analytics"): {"airport_code", "parking_lot_id"},
    ("GET", "/v1/flights/status"): {"airport_code"},
    ("GET", "/v1/parking/analytics/timeseries"): {
        "airport_code", "parking_lot_id", "days", "interval_minutes", "future_hours", "start_date", "end_date",
    },
    ("POST", "/v1/fees/calculate"): set(),
}


def _parking_request(request: Request, path: str) -> bool:
    if "cookie" in request.headers or "x-kt-login-callback" in request.headers:
        return False
    fields = _PARKING_WEB.get((request.method, path))
    if fields is None or request.scope.get("raw_path") != path.encode():
        return False
    query = request.query_params
    return all(name in fields and len(query.getlist(name)) == 1 for name in query)


def reader_keys(settings) -> tuple[ServiceKey, ...]:
    current, following = settings.transport_parking_web_token, settings.transport_parking_web_token_next
    metrics = settings.transport_metrics_token
    if metrics and metrics.get_secret_value().strip() in service_keys.read_secrets(settings):
        raise ValueError("조회 증명과 지표 토큰을 분리해야 합니다.")
    return (
        ServiceKey("admin-read", service_keys.admin_read_proof(settings)),
        ServiceKey("parking-web", service_keys.parking_proof(current), service_keys.parking_proof(following)),
        # 원문은 중복·강도 검사에만 사용하며 요청 인증에는 허용하지 않는다.
        ServiceKey("parking-source", current, following),
        ServiceKey("fuel-map", settings.transport_fuel_map_token, settings.transport_fuel_map_token_next),
        ServiceKey("ev-map", settings.transport_ev_map_token, settings.transport_ev_map_token_next),
    )


class ExternalReads:
    def __init__(self, engine, settings):
        self.engine = engine
        readers = reader_keys(settings)
        self.admin, self.parking, _, self.fuel, self.ev = readers
        self.keys = PublicApiKeys(engine, TABLES, server_keys=[
            *readers, service_keys.admin_key(settings),
            service_keys.export_key(settings), service_keys.fuel_refresh_key(settings),
        ])
        self.writing = asyncio.Lock()
        self.blocked = False

    async def purge(self):
        while True:
            try:
                async with self.engine.begin() as conn:
                    before = datetime.now(KST).date() - timedelta(days=90)
                    await purge_public_api_key_usage(conn, TABLES, before=before)
            except (SQLAlchemyError, TimeoutError):
                # 운영 지표와 무관하게 키 저장소의 일시 장애가 API 기동을 막지 않는다.
                await asyncio.sleep(3600)
            else:
                await asyncio.sleep(86400)

    @asynccontextmanager
    async def lifespan(self):
        if self.engine.dialect.name != "postgresql":
            yield
            return
        await self.keys.start()
        task = asyncio.create_task(self.purge())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await self.keys.stop()

    async def authorize(self, request: Request) -> None:
        path = route_template(request.scope)
        if not path:
            raise HTTPException(403, "허용되지 않은 요청입니다.")
        # 같은 라우터에 들어 있는 관리 API는 별도 토큰과 역할을 이미 확인한다.
        if path.startswith(("/v1/admin/", "/v1/transport/admin/")) and path != "/v1/admin/collector-status":
            return
        if any(name in request.headers for name in _OTHER_AUTH):
            raise HTTPException(401, "조회 인증 정보를 확인해 주세요.")
        gateway = request.headers.getlist("x-transport-map-client")
        if gateway and (gateway not in (["ev"], ["fuel"]) or READ_PROOF not in request.headers):
            raise HTTPException(401, "지도 세션이 필요합니다.")
        if READ_PROOF in request.headers:
            if POLICY.presented(request):
                raise HTTPException(401, "인증 방법은 하나만 사용할 수 있습니다.")
            allowed = []
            if request.method in {"GET", "HEAD"}:
                allowed.append(self.admin)
                if path in _EV:
                    allowed.append(self.ev)
                if path in _FUEL and (path != "/v1/transport/features/places" or (
                    request.query_params.get("kind") == "fuel_station" and "kinds" not in request.query_params
                )):
                    allowed.append(self.fuel)
            elif request.method == "POST" and path == "/v1/transport/fuel/nearby":
                allowed.append(self.fuel)
            elif request.method == "POST" and path == "/v1/fees/calculate":
                allowed.append(self.admin)
            if _parking_request(request, path):
                allowed.append(self.parking)
            if gateway:
                expected = self.ev if gateway == ["ev"] else self.fuel
                allowed = [key for key in allowed if key is expected]
            try:
                caller = match_service_token(allowed, request.headers.getlist(READ_PROOF))
            except ServiceTokenRejected:
                raise HTTPException(401, "조회 인증 정보를 확인해 주세요.") from None
            note_caller(request, caller)
            return
        try:
            if self.blocked:
                async with self.writing:
                    if self.blocked:
                        self.blocked = not await self.keys.refresh()
                    if self.blocked:
                        raise self.keys.reject("unavailable")
            POLICY.check(request, self.keys)
        except ApiKeyRejected as exc:
            raise public_api_key_rejection(exc) from None
        # 인증 전용 매개변수는 업무 필터·캐시·다음 쪽 주소에 넣지 않는다.
        if "key" in request.query_params:
            request.state.external_browser = True
            params = QueryParams([(k, v) for k, v in request.query_params.multi_items() if k != "key"])
            request.scope["query_string"] = str(params).encode()
            request._query_params = params


class DataHeadMiddleware:
    """FastAPI가 자동으로 열지 않는 조회 HEAD도 GET과 같은 인증·한도를 거친다."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (scope["type"] == "http" and scope["method"] == "HEAD"
                and path.startswith("/v1/transport/") and not path.startswith("/v1/transport/admin/")):
            async def headers_only(message):
                if message["type"] == "http.response.body":
                    message = {**message, "body": b""}
                await send(message)

            await self.app({**scope, "method": "GET"}, receive, headers_only)
        else:
            await self.app(scope, receive, send)
