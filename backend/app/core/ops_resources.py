"""Transport 관리자 자원 조회. 주소와 수집 대상은 서버에서만 정한다."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import httpx
from kortravelcommon.ops.context import writing_var
from kortravelcommon.ops.models import OpsResources, OpsSourceStatus
from kortravelcommon.ops.resource_snapshot import read_resources
from kortravelcommon.ops.resources import ROOT_MOUNTS
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.ops_bridge import _graphql_url

# Transport·Fuel 상시 서비스와 공용 PostgreSQL·Dagster는 모두 Odroid의 호스트 네트워크를 쓴다.
# 공용 인터페이스의 송수신량을 각 컨테이너의 트래픽으로 중복 집계하지 않는다.
CONTAINERS = (
    ("odroid", "kor-travel-transport-backend-1"),
    ("odroid", "kor-travel-transport-dagster-code-server-1"),
    ("odroid", "kor-travel-transport-frontend-1"),
    ("odroid", "kor-travel-transport-transport-api-gateway-1"),
    ("odroid", "kor-travel-transport-transport-admin-web-1"),
    ("odroid", "kor-travel-transport-fuel-fuel-api-gateway-1"),
    ("odroid", "kor-travel-transport-fuel-fuel-web-1"),
    ("odroid", "kor-travel-shared-postgres"),
    ("odroid", "kor-travel-dagster-daemon"),
    ("odroid", "kor-travel-dagster-webserver"),
)
MOUNTS = (*ROOT_MOUNTS, ("odroid", "/mnt/media"))
CACHE_SECONDS = 10
Snapshot = tuple[OpsResources, list[OpsSourceStatus], datetime]


class ResourceReader:
    """한 프로세스의 동시 조회를 합친다. 인증·요청 ID·응답 envelope는 공유하지 않는다."""

    def __init__(self, engine: AsyncEngine, settings: Settings) -> None:
        self.engine = engine
        self.prometheus = (settings.kt_ops_prometheus_url or "").strip()
        try:
            # 기존 설정은 전체 endpoint이고 Common은 origin에 /graphql을 붙인다.
            self.dagster = _graphql_url(settings.ops_dagster_graphql_url).removesuffix("/graphql")
        except (ValueError, httpx.InvalidURL):
            self.dagster = ""  # 잘못된 설정은 해당 원천만 비가용으로 둔다.
        self._lock = asyncio.Lock()
        self._cached: Snapshot | None = None
        self._expires = 0.0

    async def read(self) -> Snapshot:
        # Common의 원천별 4.5초 한도에 잠금 대기까지 포함한 전체 상한을 둔다.
        async with asyncio.timeout(5), self._lock:
            if self._cached is not None and time.monotonic() < self._expires:
                return self._cached
            # 자체 관측 요청은 호출 원장에 다시 적지 않는다. 조회 간 쿠키도 공유하지 않는다.
            token = writing_var.set(True)
            try:
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                             timeout=httpx.Timeout(4, connect=1)) as client:
                    data, sources = await read_resources(
                        self.engine, client, prometheus_url=self.prometheus, dagster_url=self.dagster,
                        container_targets=CONTAINERS, shared_network_targets=CONTAINERS,
                        mount_targets=MOUNTS, psi_unsupported_hosts=("odroid",),
                    )
            finally:
                writing_var.reset(token)
            self._cached = data, sources, datetime.now(UTC)
            self._expires = time.monotonic() + CACHE_SECONDS
            return self._cached
