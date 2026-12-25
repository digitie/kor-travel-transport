"""KRIC 공개 파일과 공공데이터포털 여객선 기준정보를 저장한다."""

from __future__ import annotations

import asyncio
import csv
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, fields
from datetime import UTC, timedelta
from importlib import resources
from typing import Any

from kric import (
    DataGoKrMaritimeClient,
    DomesticFerryPort,
    FerryShipType,
    FerryTerminal,
    FileStationInfo,
    KricFileClient,
    KricNetworkError,
    KricRateLimitError,
    PortCall,
    PortGuidelineFileClient,
    PortGuidelineLocation,
    RustfsObjectStore,
    StoredObject,
)
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.time_utils import now_utc, to_seoul
from app.models import (
    CollectionRun,
    FerryPort,
    FerryShipTypeReference,
    FerryTerminalReference,
    FerryTimetableSnapshot,
    RailStationReference,
    RawApiResponse,
    ReferenceExportState,
)
from app.services.field_completeness import CompletenessSpec, record_field_completeness
from app.services.rail_station_mapping import lock_rail_station_reference_catalog
from app.services.schema_drift import classified_error_name, is_schema_drift_error, provider_secrets, run_error_message
from app.services.reference_exports import (
    mark_reference_failure,
    promote_reference,
    reference_below_quarter,
)

logger = logging.getLogger(__name__)

KRIC_FILE_SOURCE = "kric_public_file"
MARITIME_SOURCE = "data_go_kr_maritime"
PORT_GUIDELINE_SOURCE = "data_go_kr_port_guideline"
PORT_CALL_SOURCE = "komsa_port_call"
#: KRIC 역사 위치파일의 필드 채움률 게이트 선언 필드(`services/field_completeness.py`). 영문명·전화처럼 원래 듬성한 필드는 뺀다.
RAIL_STATION_COMPLETENESS = (CompletenessSpec(RailStationReference, KRIC_FILE_SOURCE, (
    "operating_line_name", "station_type", "latitude", "longitude", "road_address", "data_reference_date")),)


@dataclass(frozen=True, slots=True)
class PortLink:
    port_name: str
    komsa_code: str
    komsa_name: str


@dataclass(frozen=True, slots=True)
class PortLocation:
    latitude: float
    longitude: float
    source: str
    provenance: dict[str, Any]


def port_table(name: str) -> dict[str, dict[str, str]]:
    """사람이 확인해 저장소에 둔 항구 표. `port_id`가 열쇠다."""
    with resources.files("app.services").joinpath(name).open(encoding="utf-8", newline="") as file:
        return {row["port_id"]: row for row in csv.DictReader(file)}


#: TAGO 항구 → KOMSA 기항지. 두 원천의 코드는 다르다. 사람이 확인한 짝만 담고 행마다 근거(`evidence`)를 남긴다.
#: 이름만 비슷한 곳은 넣지 않는다. 확인 방법은 `docs/runbooks/port-coordinates.md`.
PORT_LINKS = {key: PortLink(row["port_name"], row["komsa_code"], row["komsa_name"])
              for key, row in port_table("ferry_port_codes.csv").items()}
#: KOMSA 목록에는 없고 도로명주소 건물 자료에 터미널·대합실이 있는 항구.
PORT_BUILDINGS = port_table("ferry_port_buildings.csv")
PORT_BUILDING_SOURCE = "juso_building"
#: 두 자료에 없거나 항구와 이름이 다르지만 공공 선착장 자료에 같은 배·같은 이름의 선착장이 있는 항구.
PORT_PIERS = port_table("ferry_port_piers.csv")
PORT_PIER_SOURCE = "public_pier"
#: 같은 선착장인지 다른 자료로 충분히 확인하지 못한 곳(`estimated=Y`). 화면이 추정이라고 밝힌다.
PORT_PIER_ESTIMATE_SOURCE = "public_pier_estimate"
#: 다른 앱에 좌표로 내보내지 않는 출처. 항로 안내 점과 추정 위치다.
PORT_UNCONFIRMED_SOURCES = (PORT_GUIDELINE_SOURCE, PORT_PIER_ESTIMATE_SOURCE)
#: `raw_item_json`에 좌표의 근거를 남기는 이름.
PORT_PROVENANCE = {PORT_CALL_SOURCE: "_komsa_port_call", PORT_BUILDING_SOURCE: "_juso_building", PORT_PIER_SOURCE: "_public_pier",
                   PORT_PIER_ESTIMATE_SOURCE: "_public_pier_estimate"}
#: 받은 목록에서 이 비율보다 적게 찾으면 정상 결과로 보지 않는다. 0건도 오류 없이 오는 원천이다.
PORT_LINK_MIN_RATIO = 0.9
PORT_CALL_ENDPOINT = "komsa:port-call:all"


class RailMaritimeCollectionService:
    """저변동 철도·여객선 데이터를 Dagster job에서 안전하게 적재한다.

    항구·터미널·선박 종류는 기준정보로, 운항시간표는 항구·운항일 단위 스냅샷으로 저장한다.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        rail_fetcher: Callable[[], Awaitable[tuple[FileStationInfo, ...]]] | None = None,
        port_guideline_fetcher: Callable[[], Awaitable[tuple[PortGuidelineLocation, ...]]] | None = None,
        maritime_client_factory: Callable[..., DataGoKrMaritimeClient] = DataGoKrMaritimeClient,
    ) -> None:
        self.settings = settings
        self._rail_fetcher = rail_fetcher
        self._port_guideline_fetcher = port_guideline_fetcher
        self._maritime_client_factory = maritime_client_factory

    async def collect_rail_reference(
        self, session: AsyncSession, *, trigger: str = "dagster_rail"
    ) -> dict[str, Any]:
        if not self.settings.rail_reference_collection_enabled:
            return {"status": "skipped", "reason": "rail reference collection is disabled"}
        latest_success = await session.scalar(
            select(CollectionRun.finished_at)
            .where(
                CollectionRun.trigger == "dagster_rail",
                CollectionRun.status == "success",
                CollectionRun.finished_at.is_not(None),
            )
            .order_by(CollectionRun.finished_at.desc())
            .limit(1)
        )
        previous = await session.get(ReferenceExportState, ("rail-station", "nationwide"))
        if latest_success is not None:
            if latest_success.tzinfo is None:
                latest_success = latest_success.replace(tzinfo=UTC)
            # Map 플래그를 켰는데 head가 없으면 최근 성공(플래그 OFF 수집)이 있어도 due다 — rail-stations export가
            # 최대 2일 동안 503으로 남지 않게 첫 head를 바로 만든다.
            bootstrap = self.settings.transport_map_current_enabled and previous is None
            if not bootstrap and now_utc() - latest_success < timedelta(days=2):
                return {"status": "skipped", "reason": "KRIC rail reference is not due for 48 hours"}
        previous_count = len(previous.member_ids) if previous else await session.scalar(
            select(func.count()).select_from(RailStationReference).where(RailStationReference.source == KRIC_FILE_SOURCE),
        )
        run = await self._start_run(session, trigger)
        run_id = run.id
        try:
            stations, archive = await self._confirmed_rail_stations()
            if reference_below_quarter(previous_count, len(stations)):
                stations, archive = await self._confirmed_rail_stations()
                if reference_below_quarter(previous_count, len(stations)):
                    raise ValueError("철도 위치파일 급감 목록은 이전 성공집합을 보존합니다")
            # 파일 다운로드는 잠금 밖에서 끝내고, 기준 역 DB 반영 동안만 매핑 저장과 직렬화한다.
            await lock_rail_station_reference_catalog(session)
            current_head = await session.scalar(select(ReferenceExportState).where(
                ReferenceExportState.kind == "rail-station", ReferenceExportState.scope_key == "nationwide",
            ).with_for_update())
            if current_head and reference_below_quarter(len(current_head.member_ids), len(stations)):
                raise ValueError("최근 성공집합보다 급감한 철도 위치파일은 승인하지 않습니다")
            collected_at = now_utc()
            stored = 0
            for station in stations:
                await self._upsert_rail_station(session, station, collected_at)
                stored += 1
            if self.settings.transport_map_current_enabled:
                await session.flush()
                keys = self._rail_keys(stations)
                ids = list((await session.scalars(select(RailStationReference.id).where(
                    RailStationReference.source == KRIC_FILE_SOURCE, RailStationReference.identity_key.in_(keys),
                ))).all())
                if len(ids) != len(keys):
                    raise ValueError("저장된 역사 source membership이 일치하지 않습니다")
                await promote_reference(session, kind="rail-station", scope="nationwide", run_id=run_id,
                                        confirmed_at=collected_at, member_ids=ids,
                                        proof={"complete": True, "item_count": len(ids),
                                               "contract": "python-kric-api:dataset1294:validated-xlsx-v1",
                                               "artifact_sha256": archive.checksum_sha256 if archive else None,
                                               "artifact_bytes": archive.byte_size if archive else None,
                                               "injected_fixture": self._rail_fetcher is not None})
            completeness = await record_field_completeness(
                session, run_id=run_id, source=KRIC_FILE_SOURCE, specs=RAIL_STATION_COMPLETENESS,
                collected_at=collected_at, settings=self.settings,
            )
            await self._store_summary_response(
                session,
                run_id,
                KRIC_FILE_SOURCE,
                "data.kric.go.kr:dataset-1294",
                {
                    "station_count": stored,
                    "rustfs_bucket": archive.bucket if archive else None,
                    "rustfs_object_key": archive.object_key if archive else None,
                    "rustfs_checksum_sha256": archive.checksum_sha256 if archive else None,
                },
            )
            await self._finish_run(session, run_id, "success")
            logger.info("rail reference collection finished run_id=%s station_count=%s", run_id, stored)
            return {"status": "success", "run_id": run_id, "station_count": stored, **completeness.summary()}
        except asyncio.CancelledError as exc:
            await self._fail_run(session, run_id, exc, reference_kind="rail-station")
            raise
        except Exception as exc:
            await self._fail_run(session, run_id, exc, reference_kind="rail-station")
            raise

    async def collect_maritime_reference(
        self, session: AsyncSession, *, trigger: str = "dagster_maritime"
    ) -> dict[str, Any]:
        if not self.settings.maritime_reference_collection_enabled:
            return {"status": "skipped", "reason": "maritime reference collection is disabled"}
        if not self.settings.data_go_kr_service_key:
            return {"status": "skipped", "reason": "DATA_GO_KR_SERVICE_KEY is required"}

        run = await self._start_run(session, trigger)
        run_id = run.id
        try:
            summary = await self._collect_maritime_data(session, run_id)
            await self._store_summary_response(
                session, run_id, MARITIME_SOURCE, "data.go.kr:maritime-reference", summary
            )
            status = "partial_success" if summary["port_location_failed_calls"] or summary["port_location_deferred_count"] else "success"
            await self._finish_run(session, run_id, status)
            logger.info("maritime reference collection finished run_id=%s summary=%s", run_id, summary)
            return {"status": status, "run_id": run_id, **summary}
        except asyncio.CancelledError as exc:
            await self._fail_run(session, run_id, exc, reference_kind="ferry-port")
            raise
        except Exception as exc:
            await self._fail_run(session, run_id, exc, reference_kind="ferry-port")
            raise

    async def collect_ferry_timetables(
        self, session: AsyncSession, *, trigger: str = "dagster_ferry_timetable"
    ) -> dict[str, Any]:
        """오늘부터 설정된 보관 범위의 항구별 운항시간표를 DB에 보충한다.

        최초 실행만 모든 항구·운항일을 채운다. 이후에는 새로 추가된 운항일과 당일
        시간표만 provider에서 갱신해 호출량을 예측 가능하게 유지한다.
        """
        if not self.settings.ferry_timetable_collection_enabled:
            return {"status": "skipped", "reason": "ferry timetable collection is disabled"}
        if not self.settings.data_go_kr_service_key:
            return {"status": "skipped", "reason": "DATA_GO_KR_SERVICE_KEY is required"}

        run = await self._start_run(session, trigger)
        try:
            summary = await self._collect_ferry_timetables(session)
            await self._store_summary_response(
                session, run.id, MARITIME_SOURCE, "data.go.kr:ferry-timetable", summary
            )
            status = "partial_success" if summary["failed_provider_calls"] else "success"
            await self._finish_run(session, run.id, status)
            logger.info("ferry timetable collection finished run_id=%s summary=%s", run.id, summary)
            return {"status": status, "run_id": run.id, **summary}
        except asyncio.CancelledError as exc:
            await self._fail_run(session, run.id, exc)
            raise
        except Exception as exc:
            await self._fail_run(session, run.id, exc)
            raise

    async def _collect_ferry_timetables(self, session: AsyncSession) -> dict[str, int]:
        key = self.settings.data_go_kr_service_key
        assert key is not None
        today = to_seoul(now_utc()).date()
        service_dates = tuple(
            today + timedelta(days=offset)
            for offset in range(self.settings.ferry_timetable_storage_days)
        )
        last_service_date = service_dates[-1]
        await session.execute(
            delete(FerryTimetableSnapshot).where(
                or_(
                    FerryTimetableSnapshot.service_date < today,
                    FerryTimetableSnapshot.service_date > last_service_date,
                )
            )
        )
        # 최초 10일 backfill 도중 provider가 제한·timeout을 반환해도 범위 정리는 남긴다.
        await session.commit()
        ports = tuple(
            (await session.execute(
                select(FerryPort)
                .where(FerryPort.source == MARITIME_SOURCE)
                .order_by(FerryPort.port_id)
            )).scalars().all()
        )
        length = func.jsonb_array_length if session.get_bind().dialect.name == "postgresql" else func.json_array_length
        snapshots = (await session.execute(select(
            FerryTimetableSnapshot.source, FerryTimetableSnapshot.departure_port_id,
            FerryTimetableSnapshot.service_date, FerryTimetableSnapshot.collected_at,
            length(FerryTimetableSnapshot.items_json).label("operation_count"),
        ).where(FerryTimetableSnapshot.source == MARITIME_SOURCE,
                FerryTimetableSnapshot.service_date.in_(service_dates)))).all()
        by_port_date = {
            (snapshot.source, snapshot.departure_port_id, snapshot.service_date): snapshot
            for snapshot in snapshots
        }
        collected_at = now_utc()
        provider_calls = 0
        failed_provider_calls = 0
        consecutive_network_failures = 0
        reused = 0
        operation_count = 0
        last_call_at = None
        async with self._maritime_client_factory(key, timeout=self.settings.api_timeout_seconds) as client:
            # 모든 항구의 오늘 누락분을 먼저 채운 뒤 내일 이후를 보충한다.
            # 항구 하나의 10일치를 먼저 채우면 호출 예산 뒤쪽 항구가 계속 밀린다.
            for service_date in service_dates:
                for port in ports:
                    snapshot = by_port_date.get((port.source, port.port_id, service_date))
                    is_today_snapshot = snapshot is not None and service_date == today
                    snapshot_collected_at = (
                        snapshot.collected_at.replace(tzinfo=UTC)
                        if snapshot is not None and snapshot.collected_at.tzinfo is None
                        else snapshot.collected_at if snapshot is not None else None
                    )
                    is_fresh_today = (
                        is_today_snapshot
                        and snapshot_collected_at is not None
                        and collected_at - snapshot_collected_at < timedelta(days=1)
                    )
                    if snapshot is not None and (service_date > today or is_fresh_today):
                        reused += 1
                        operation_count += snapshot.operation_count or 0
                        continue
                    if provider_calls >= self.settings.ferry_timetable_collection_max_provider_calls:
                        # 이후 날짜에 이미 저장된 시간표도 재사용/잔여 집계에 포함한다.
                        # 예산 소진은 외부 요청만 중단하며 저장 범위 확인은 끝까지 한다.
                        continue
                    if last_call_at is not None:
                        elapsed = (now_utc() - last_call_at).total_seconds()
                        wait_seconds = self.settings.ferry_timetable_collection_interval_seconds - elapsed
                        if wait_seconds > 0:
                            await asyncio.sleep(wait_seconds)
                    # 실패도 동일 호출 예산에 포함한다. 한 항구의 일시적인 네트워크 실패가
                    # 전체 누락 보충을 막지 않게 하되 연속 3회면 중단하고 재시도하지 않는다.
                    provider_calls += 1
                    try:
                        operations = await client.get_domestic_ship_operations(
                            departure_port_id=port.port_id,
                            departure_date=service_date,
                        )
                    except KricNetworkError:
                        failed_provider_calls += 1
                        consecutive_network_failures += 1
                        if consecutive_network_failures >= 3:
                            raise
                        continue
                    finally:
                        last_call_at = now_utc()
                    consecutive_network_failures = 0
                    items = [_ferry_operation_payload(item) for item in operations]
                    operation_count += len(items)
                    await _upsert_ferry_timetable_snapshot(
                        session,
                        source=port.source,
                        departure_port_id=port.port_id,
                        service_date=service_date,
                        collected_at=now_utc(),
                        items_json=items,
                    )
                    # 호출 하나의 성공 결과를 즉시 durable하게 만든다. 이후 호출이 실패해도
                    # 이미 채운 항구·운항일은 API가 DB에서 반환할 수 있다.
                    await session.commit()
        deferred_snapshot_count = len(ports) * len(service_dates) - reused - provider_calls + failed_provider_calls
        return {
            "port_count": len(ports),
            "service_date_count": len(service_dates),
            "provider_calls": provider_calls,
            "failed_provider_calls": failed_provider_calls,
            "reused_snapshot_count": reused,
            "operation_count": operation_count,
            "deferred_snapshot_count": deferred_snapshot_count,
        }

    @staticmethod
    def _rail_keys(stations):
        keys = [_identity(s.rail_operator_name, s.operating_line_name, s.station_number, s.station_name) for s in stations]
        if (not stations or len(stations) > 10000 or any(not s.station_name for s in stations)
                or len(set(keys)) != len(keys)):
            raise ValueError("철도 위치파일의 빈 목록·누락 역명·중복 identity는 승인하지 않습니다")
        return keys

    async def _confirmed_rail_stations(self):
        for attempt in range(2):
            stations, archive = await self._fetch_rail_stations()
            try:
                if self.settings.transport_map_current_enabled:
                    # 엄격 identity는 Map membership용이다. 플래그 OFF는 이전처럼 중복 identity의 마지막 값이 이긴다.
                    self._rail_keys(stations)
                if archive is None and self._rail_fetcher is None:
                    raise ValueError("검증된 XLSX 보관 receipt가 없습니다")
                if archive is not None and (archive.byte_size <= 0 or len(archive.checksum_sha256) != 64
                        or any(c not in "0123456789abcdef" for c in archive.checksum_sha256.lower())):
                    raise ValueError("XLSX 보관 receipt가 유효하지 않습니다")
                return stations, archive
            except ValueError:
                if attempt:
                    raise
        raise AssertionError("unreachable")

    async def _fetch_rail_stations(self) -> tuple[tuple[FileStationInfo, ...], StoredObject | None]:
        if self._rail_fetcher is not None:
            return await self._rail_fetcher(), None
        if not self.settings.rustfs_is_configured:
            raise RuntimeError("RustFS configuration is required for enabled rail reference collection")
        assert self.settings.rustfs_endpoint_url is not None
        assert self.settings.rustfs_access_key_id is not None
        assert self.settings.rustfs_secret_access_key is not None
        async with RustfsObjectStore.from_s3_compatible_settings(
            endpoint_url=self.settings.rustfs_endpoint_url,
            bucket=self.settings.rustfs_bucket,
            access_key_id=self.settings.rustfs_access_key_id,
            secret_access_key=self.settings.rustfs_secret_access_key,
            region_name=self.settings.rustfs_region_name,
            prefix=self.settings.rustfs_raw_prefix,
            allow_insecure_http=self.settings.rustfs_allow_insecure_http,
        ) as store, KricFileClient(timeout=self.settings.api_timeout_seconds) as client:
            return await client.get_nationwide_station_info_to_rustfs(store)

    @staticmethod
    def _port_keys(ports):
        keys = [(p.port_id, p.port_name) for p in ports]
        if (not keys or len(keys) > 2000 or any(not key[0] or not key[1] for key in keys)
                or len({key[0] for key in keys}) != len(keys)):
            raise ValueError("빈 항구 목록·이름/코드 누락·중복은 승인할 수 없습니다")
        return sorted(keys)

    async def _confirmed_ports(self, client):
        for attempt in range(2):
            ports = tuple([item async for item in client.iter_ports(page_size=100, max_pages=20)])
            try:
                if self.settings.transport_map_current_enabled:
                    # 엄격 identity는 Map membership용이다. 플래그 OFF는 이전처럼 id 없는 항구만 저장에서 건너뛴다.
                    self._port_keys(ports)
                return ports
            except ValueError:
                if attempt:
                    raise
        raise AssertionError("unreachable")

    async def _collect_maritime_data(self, session: AsyncSession, run_id: int) -> dict[str, int]:
        key = self.settings.data_go_kr_service_key
        assert key is not None
        previous = await session.get(ReferenceExportState, ("ferry-port", "ports"))
        previous_count = len(previous.member_ids) if previous else await session.scalar(
            select(func.count()).select_from(FerryPort).where(FerryPort.source == MARITIME_SOURCE),
        )
        await session.rollback()
        _guidelines, archive = await self._fetch_port_guidelines()
        # 항만가이드라인은 항로 안내 자료로만 보관한다. 어느 한 점도 승선 항구로 쓰지 않는다.
        locations: dict[str, tuple[PortLocation | None, bool]] = {}
        async with self._maritime_client_factory(key, timeout=self.settings.api_timeout_seconds) as client:
            # 공공데이터 호출량을 예측 가능하게 유지하려고 동시에 세 요청을 보내지 않는다.
            # Provider iterator는 page budget을 넘기면 오류로 끝나므로 첫 페이지 하나만
            # 성공으로 저장하는 일을 막는다. 실시간 운항시간표에는 사용하지 않는다.
            ports = await self._confirmed_ports(client)
            if reference_below_quarter(previous_count, len(ports)):
                ports = await self._confirmed_ports(client)
                if reference_below_quarter(previous_count, len(ports)):
                    raise ValueError("항구 급감 집합을 권위 있는 total receipt 없이 승인하지 않습니다")
            collected_at = now_utc()
            terminals = tuple([item async for item in client.iter_ferry_terminals(page_size=100, max_pages=20)])
            ship_types = tuple([item async for item in client.iter_ferry_ship_types(page_size=100, max_pages=20)])
            calls = await self._port_calls(session, run_id, client)
            missing = 0
            for port in ports:
                if not port.port_id:
                    continue
                for table, source in ((PORT_BUILDINGS, PORT_BUILDING_SOURCE), (PORT_PIERS, PORT_PIER_SOURCE)):
                    place = table.get(port.port_id)
                    if place and place["port_name"] == port.port_name:
                        source = PORT_PIER_ESTIMATE_SOURCE if place.get("estimated") == "Y" else source
                        locations[port.port_id] = PortLocation(
                            float(place["latitude"]), float(place["longitude"]), source, dict(place)), True
                        break
                if port.port_id in locations:
                    continue
                link = PORT_LINKS.get(port.port_id)
                if link is None or link.port_name != port.port_name:
                    # 짝이 없거나 이름이 바뀐 항구. 목록을 확인했으면 예전에 이은 KOMSA 좌표를 푼다.
                    if calls is not None:
                        locations[port.port_id] = None, True
                    continue
                call = _linked_call(calls, link) if calls is not None else None
                location = PortLocation(call.latitude, call.longitude, PORT_CALL_SOURCE, dict(call.raw)) if call else None
                locations[port.port_id] = location, calls is not None and location is not None
                missing += calls is not None and location is None
            if missing:
                logger.warning("KOMSA 기항지 목록에서 찾지 못한 항구 %s곳. 지금 좌표를 그대로 둡니다", missing)
            # 좌표 보충의 별도 receipt commit이 모두 끝난 뒤 마지막 성공 범위를 다시 잠근다.
            current_head = await session.scalar(select(ReferenceExportState).where(
                ReferenceExportState.kind == "ferry-port", ReferenceExportState.scope_key == "ports",
            ).with_for_update())
            if current_head and reference_below_quarter(len(current_head.member_ids), len(ports)):
                raise ValueError("최근 성공집합보다 급감한 항구 목록은 보존합니다")
            for port in ports:
                if port.port_id:
                    location, verified = locations.get(port.port_id, (None, False))
                    await self._upsert_port(session, port, collected_at, location, location_verified=verified)
            for terminal in terminals:
                if terminal.terminal_id:
                    await self._upsert_terminal(session, terminal, collected_at)
            for ship_type in ship_types:
                if ship_type.ship_type_id:
                    await self._upsert_ship_type(session, ship_type, collected_at)

        if self.settings.transport_map_current_enabled:
            await session.flush()
            ids = list((await session.scalars(select(FerryPort.id).where(
                FerryPort.source == MARITIME_SOURCE, FerryPort.port_id.in_([p.port_id for p in ports]),
            ))).all())
            if len(ids) != len(ports):
                raise ValueError("저장된 항구 membership이 일치하지 않습니다")
            await promote_reference(session, kind="ferry-port", scope="ports", run_id=run_id,
                                    confirmed_at=collected_at, member_ids=ids,
                                    proof={"complete": True, "item_count": len(ports),
                                           "contract": "python-kric-api:iter_ports:bounded-full-list-v1",
                                           "wire_total_receipt": False,
                                           "coordinate_count": sum(location is not None for location, _ in locations.values()),
                                           "coordinate_deferred": sum(not verified for _, verified in locations.values())})
        return {
            "port_count": len(ports),
            "terminal_count": len(terminals),
            "ship_type_count": len(ship_types),
            "port_location_count": sum(location is not None for location, _verified in locations.values()),
            "port_location_deferred_count": sum(not verified for _location, verified in locations.values()),
            "port_location_missing_count": missing,
            "port_guideline_object_stored": int(archive is not None),
            "port_location_failed_calls": int(await session.scalar(select(func.count()).select_from(RawApiResponse).where(
                RawApiResponse.collection_run_id == run_id, RawApiResponse.source == PORT_CALL_SOURCE,
                RawApiResponse.parse_status == "failed",
            )) or 0),
            # 그중 원천 형식 변경(`*SchemaDriftError`)으로 실패한 호출 수.
            "port_location_drift": int(await session.scalar(select(func.count()).select_from(RawApiResponse).where(
                RawApiResponse.collection_run_id == run_id, RawApiResponse.source == PORT_CALL_SOURCE,
                RawApiResponse.parse_status == "failed", RawApiResponse.parse_error.like("%SchemaDriftError%"),
            )) or 0),
        }

    async def _port_calls(
        self, session: AsyncSession, run_id: int, client: DataGoKrMaritimeClient,
    ) -> dict[str, PortCall] | None:
        """전국 기항지(코드 → 기항지). 성공은 30일, 실패는 하루 동안 다시 부르지 않는다. 쓸 목록이 없으면 None."""
        # 예약만 잠근다. 네트워크 대기 중 트랜잭션을 잡고 있지 않는다.
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            await session.execute(text("SELECT pg_advisory_xact_lock(420052)"))
        previous = await session.scalar(select(RawApiResponse).where(
            RawApiResponse.source == PORT_CALL_SOURCE, RawApiResponse.endpoint == PORT_CALL_ENDPOINT,
        ).order_by(RawApiResponse.received_at.desc(), RawApiResponse.id.desc()).limit(1))
        now = now_utc()
        if previous is not None:
            received = previous.received_at.replace(tzinfo=UTC) if previous.received_at.tzinfo is None else previous.received_at
            done = previous.parse_status == "success"
            if now - received < timedelta(days=30 if done else 1):
                body = previous.body_text
                await session.commit()
                if not done:
                    return None
                calls = {item["port_code"]: PortCall(**item) for item in json.loads(body)}
                if _enough_links(calls):
                    return calls
                # 짝 표가 바뀌어 저장한 목록으로는 모자란다. 새로 받는다.
        reservation = RawApiResponse(collection_run_id=run_id, source=PORT_CALL_SOURCE, endpoint=PORT_CALL_ENDPOINT,
            request_params_json={}, status_code=0,
            body_text="null", received_at=now, parse_status="pending", parse_error=None)
        session.add(reservation)
        await session.commit()
        try:
            items = await client.get_all_port_calls()
            calls = {item.port_code: item for item in items}
            if not _enough_links(calls):
                raise ValueError(f"KOMSA 기항지 {len(calls)}곳에서 이어 둔 항구를 대부분 찾지 못했습니다")
            reservation.body_text = json.dumps([_port_call_json(item) for item in items], ensure_ascii=False)
            reservation.status_code = 200
            reservation.parse_status = "success"
            await session.commit()
            return calls
        except Exception as exc:
            # 기본 항구/시간표 수집은 계속한다. 서비스키가 들어간 예외 문자열은 저장하지 않는다.
            reservation.parse_status = "failed"
            reservation.parse_error = (classified_error_name(exc, (KricRateLimitError,))
                                       or run_error_message(exc, secrets=provider_secrets(self.settings)))
            await session.commit()
            # 좌표 보충은 항구 기준정보의 부가 단계다. 형식 변경도 항구 전체 갱신을 멈추지 않고 기록·집계한다
            # (`port_location_drift`, 영수증 parse_error에 사라진 필드).
            logger.warning("port call list failed error_type=%s %s", type(exc).__name__,
                           reservation.parse_error if is_schema_drift_error(exc) else "")
            return None

    async def _fetch_port_guidelines(self) -> tuple[tuple[PortGuidelineLocation, ...], StoredObject | None]:
        if not self.settings.port_guideline_collection_enabled:
            return (), None
        if self._port_guideline_fetcher is not None:
            return await self._port_guideline_fetcher(), None
        if not self.settings.rustfs_is_configured:
            raise RuntimeError("RustFS configuration is required for enabled port guideline collection")
        assert self.settings.rustfs_endpoint_url is not None
        assert self.settings.rustfs_access_key_id is not None
        assert self.settings.rustfs_secret_access_key is not None
        async with RustfsObjectStore.from_s3_compatible_settings(
            endpoint_url=self.settings.rustfs_endpoint_url,
            bucket=self.settings.rustfs_bucket,
            access_key_id=self.settings.rustfs_access_key_id,
            secret_access_key=self.settings.rustfs_secret_access_key,
            region_name=self.settings.rustfs_region_name,
            prefix=self.settings.rustfs_raw_prefix,
            allow_insecure_http=self.settings.rustfs_allow_insecure_http,
        ) as store, PortGuidelineFileClient(timeout=self.settings.api_timeout_seconds) as client:
            return await client.get_locations_to_rustfs(store)

    async def _start_run(self, session: AsyncSession, trigger: str) -> CollectionRun:
        run = CollectionRun(
            started_at=now_utc(),
            finished_at=None,
            status="running",
            trigger=trigger,
            error_message=None,
        )
        session.add(run)
        await session.commit()
        return run

    async def _finish_run(self, session: AsyncSession, run_id: int, status: str) -> None:
        run = await session.get(CollectionRun, run_id)
        assert run is not None
        run.status = status
        run.finished_at = now_utc()
        await session.commit()

    async def _fail_run(self, session: AsyncSession, run_id: int, exc: BaseException, *, reference_kind: str | None = None) -> None:
        await session.rollback()
        if reference_kind:
            await mark_reference_failure(session, kind=reference_kind, run_id=run_id, error=type(exc).__name__)
        run = await session.get(CollectionRun, run_id)
        if run is not None:
            run.status = "failed"
            run.finished_at = now_utc()
            run.error_message = _safe_error(exc, self.settings)
            await session.commit()

    async def _store_summary_response(
        self, session: AsyncSession, run_id: int, source: str, endpoint: str, summary: Mapping[str, Any]
    ) -> None:
        session.add(
            RawApiResponse(
                collection_run_id=run_id,
                source=source,
                endpoint=endpoint,
                request_params_json=None,
                status_code=200,
                body_text=json.dumps(dict(summary), ensure_ascii=False, sort_keys=True),
                received_at=now_utc(),
                parse_status="success",
                parse_error=None,
            )
        )

    async def _upsert_rail_station(
        self, session: AsyncSession, item: FileStationInfo, collected_at: Any
    ) -> None:
        identity = _identity(item.rail_operator_name, item.operating_line_name, item.station_number, item.station_name)
        row = await session.scalar(
            select(RailStationReference).where(
                RailStationReference.source == KRIC_FILE_SOURCE,
                RailStationReference.identity_key == identity,
            )
        )
        values = {
            "rail_operator_name": item.rail_operator_name, "operating_line_name": item.operating_line_name,
            "station_type": item.station_type, "station_number": item.station_number, "station_name": item.station_name,
            "english_name": item.english_name, "longitude": item.longitude, "latitude": item.latitude,
            "lot_address": item.lot_address, "road_address": item.road_address,
            "station_phone_number": item.station_phone_number, "data_reference_date": item.data_reference_date,
            "last_seen_at": collected_at, "raw_item_json": dict(item.raw),
        }
        if row is None:
            session.add(
                RailStationReference(
                    source=KRIC_FILE_SOURCE,
                    identity_key=identity,
                    first_seen_at=collected_at,
                    **values,
                )
            )
        else:
            from app.services.rail_locations import preserve_rail_address_location

            preserve_rail_address_location(row, values)
            for name, value in values.items():
                setattr(row, name, value)

    async def _upsert_port(
        self, session: AsyncSession, item: DomesticFerryPort, collected_at: Any,
        location: PortLocation | None,
        *, location_verified: bool = False,
    ) -> None:
        assert item.port_id is not None
        row = await session.scalar(
            select(FerryPort).where(FerryPort.source == MARITIME_SOURCE, FerryPort.port_id == item.port_id).with_for_update()
        )
        values = {
            "port_name": item.port_name, "last_seen_at": collected_at, "raw_item_json": dict(item.raw),
        }
        if row is not None and row.location_source == "admin_manual" and row.port_name == item.port_name:
            values["raw_item_json"]["_manual_location"] = (row.raw_item_json or {}).get("_manual_location")
        elif location is not None:
            values.update(latitude=location.latitude, longitude=location.longitude,
                          location_source=location.source, location_point_count=1)
            values["raw_item_json"][PORT_PROVENANCE[location.source]] = location.provenance
        elif (row is None or row.location_source == PORT_GUIDELINE_SOURCE or
              row.port_name != item.port_name or
              (location_verified and row.location_source not in ("vworld_place", "kakao_place"))):
            # KOMSA 무결과는 KOMSA 연결만 해제한다. 별도 장소 검색에서 검증한 시설 좌표는 보존한다.
            values.update(latitude=None, longitude=None, location_source=None, location_point_count=0)
        elif row.raw_item_json:
            for provenance in (*PORT_PROVENANCE.values(), "_vworld_place", "_kakao_place"):
                if provenance in row.raw_item_json:
                    values["raw_item_json"][provenance] = row.raw_item_json[provenance]
        if row is None:
            session.add(
                FerryPort(
                    source=MARITIME_SOURCE,
                    port_id=item.port_id,
                    first_seen_at=collected_at,
                    **values,
                )
            )
        else:
            for name, value in values.items():
                setattr(row, name, value)

    async def _upsert_terminal(self, session: AsyncSession, item: FerryTerminal, collected_at: Any) -> None:
        assert item.terminal_id is not None
        row = await session.scalar(
            select(FerryTerminalReference).where(
                FerryTerminalReference.source == MARITIME_SOURCE,
                FerryTerminalReference.terminal_id == item.terminal_id,
            )
        )
        values = {
            "terminal_name": item.terminal_name,
            "address": item.address,
            "telephone": item.telephone,
            "last_seen_at": collected_at,
            "raw_item_json": dict(item.raw),
        }
        if row is None:
            session.add(
                FerryTerminalReference(
                    source=MARITIME_SOURCE,
                    terminal_id=item.terminal_id,
                    first_seen_at=collected_at,
                    **values,
                )
            )
        else:
            for name, value in values.items():
                setattr(row, name, value)

    async def _upsert_ship_type(self, session: AsyncSession, item: FerryShipType, collected_at: Any) -> None:
        assert item.ship_type_id is not None
        row = await session.scalar(
            select(FerryShipTypeReference).where(
                FerryShipTypeReference.source == MARITIME_SOURCE,
                FerryShipTypeReference.ship_type_id == item.ship_type_id,
            )
        )
        values = {
            "ship_type_name": item.ship_type_name,
            "last_seen_at": collected_at,
            "raw_item_json": dict(item.raw),
        }
        if row is None:
            session.add(
                FerryShipTypeReference(
                    source=MARITIME_SOURCE,
                    ship_type_id=item.ship_type_id,
                    first_seen_at=collected_at,
                    **values,
                )
            )
        else:
            for name, value in values.items():
                setattr(row, name, value)


def _identity(*values: str | None) -> str:
    return "|".join((value or "").strip() for value in values)


def _safe_error(exc: BaseException, settings: Settings | None = None) -> str:
    if settings is not None and is_schema_drift_error(exc):
        return run_error_message(exc, secrets=provider_secrets(settings))
    return f"{type(exc).__name__}: {str(exc)[:500]}"


def _ferry_operation_payload(item: Any) -> dict[str, str | None]:
    """provider 객체를 공개 API와 같은 안정된 JSON 계약으로 축소한다."""
    return {
        "vessel_name": item.vessel_name,
        "departure_port_name": item.departure_port_name,
        "arrival_port_name": item.arrival_port_name,
        "departure_planned_time": item.departure_planned_time,
        "arrival_planned_time": item.arrival_planned_time,
        "fare": item.fare,
    }


async def _upsert_ferry_timetable_snapshot(
    session: AsyncSession,
    *,
    source: str,
    departure_port_id: str,
    service_date: Any,
    collected_at: Any,
    items_json: list[dict[str, str | None]],
) -> None:
    """API lazy fill과 Dagster가 경합해도 항구·운항일당 한 스냅샷만 남긴다."""
    values = {
        "source": source,
        "departure_port_id": departure_port_id,
        "service_date": service_date,
        "collected_at": collected_at,
        "items_json": items_json,
    }
    dialect_name = session.bind.dialect.name if session.bind is not None else ""
    if dialect_name == "postgresql":
        statement = postgresql_insert(FerryTimetableSnapshot).values(**values)
    elif dialect_name == "sqlite":
        statement = sqlite_insert(FerryTimetableSnapshot).values(**values)
    else:
        raise RuntimeError(f"unsupported ferry timetable database dialect: {dialect_name}")
    statement = statement.on_conflict_do_update(
        index_elements=["source", "departure_port_id", "service_date"],
        set_={
            "collected_at": statement.excluded.collected_at,
            "items_json": statement.excluded.items_json,
        },
    )
    await session.execute(statement)


def _port_call_json(item: PortCall) -> dict[str, Any]:
    return {field.name: getattr(item, field.name) for field in fields(item)} | {"raw": dict(item.raw)}


def _linked_call(calls: Mapping[str, PortCall], link: PortLink) -> PortCall | None:
    """확인해 둔 코드의 기항지. 코드가 다른 곳에 다시 쓰였거나 국내 좌표가 아니면 쓰지 않는다."""
    item = calls.get(link.komsa_code)
    if item is None or item.port_name != link.komsa_name or item.latitude is None or item.longitude is None:
        return None
    return item if 32 <= item.latitude <= 39.5 and 124 <= item.longitude <= 132 else None


def _enough_links(calls: Mapping[str, PortCall]) -> bool:
    return sum(_linked_call(calls, link) is not None for link in PORT_LINKS.values()) >= len(PORT_LINKS) * PORT_LINK_MIN_RATIO
