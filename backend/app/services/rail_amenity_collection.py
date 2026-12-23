"""KRIC 역사 편의시설 공개 파일 16개를 6개월에 한 번(1월·7월) 확인해 바뀐 것만 받는다.

포털 상세 화면의 수정일이 게시한 파일과 같으면 받지 않는다. 포털은 자동 반복 호출을 자제해 달라고 안내한다. 역마다 부르지 않으며 인증키도
쓰지 않는다. 열이 바뀌거나 행이 크게 준 파일은 게시하지 않고 옛 자료를 유지한다. 역을 정하지 못한 파일 역도 그대로 저장하고 수를 남긴다.
받은 원본은 메모리에서만 읽고 저장하지 않는다. 개인 정보를 뺀 사본(`rail_amenity_copy`)만 RustFS에 두고 게시도 그 사본으로 한다.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

from kortravelcommon.snapshot_shrink import check_snapshot_shrink
from kric import (
    STATION_AMENITY_DATASETS, KricFileClient, KricFileDatasetInfo, KricNetworkError, KricRateLimitError, KricServerError,
    RustfsObjectStore,
)
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.time_utils import now_utc
from app.models import CollectionRun, RailAmenityFile, RailAmenityStation, RailStationReference, RawApiResponse, ReferenceExportState
from app.services.export_rail_timetable import KRIC_FILE_SCOPE, RAIL_REFERENCE_KIND
from app.services.kric_collection import aware
from app.services.rail_amenity_copy import build_copy, read_copy
from app.services.rail_amenity_names import StationName, amenity_station_key, unique_station_keys
from app.services.rail_maritime_collection import KRIC_FILE_SOURCE
from app.services.schema_drift import SOURCE_SCHEMA_DRIFT, is_schema_drift_error, provider_secrets, run_error_message

logger = logging.getLogger(__name__)

TRIGGER = "dagster_rail_amenities"
SOURCE = "kric_station_amenities"
#: 확인을 마친 파일을 다시 확인하는 간격. 일정은 1월과 7월의 2~8일에 돌아 정상이면 그달 첫 실행만 포털을 부른다.
#: 배포 뒤 손으로 한 번 받은 자료가 이보다 새것이면 다음 일정은 건너뛴다.
CHECK_AFTER = timedelta(days=20)
#: 게시하지 못한 파일은 다음 날 다시 확인한다. 실행 시각이 흔들려 24시간보다 짧게 둔다.
RETRY_AFTER = timedelta(hours=20)
#: 파일 사이의 쉬는 시간.
REQUEST_INTERVAL_SECONDS = 5
#: 새 파일의 행이 이 비율보다 많이 줄면 게시하지 않는다.
MAX_DROP_RATIO = 0.2
#: 못 이은 파일 역이 전보다 이만큼 넘게 늘면 게시하되 실행을 `partial`로 끝내 드러낸다.
UNLINKED_INCREASE_ALERT = 10
#: 읽는 방법이나 저장 항목을 바꾸면 올린다. 수정일이 같은 파일도 다시 받아 읽는다.
PARSER_REVISION = 1
ROW_DROP = "ROW_COUNT_DROP"


class AmenityFileRejected(Exception):
    """받은 파일의 내용이 이상해 게시하지 않는다."""


async def published_station_names(session: AsyncSession) -> dict[StationName, str]:
    """철도역 export가 지금 내는 도시철도역을 이름으로 찾는 표."""
    head = await session.get(ReferenceExportState, (RAIL_REFERENCE_KIND, KRIC_FILE_SCOPE))
    query = select(RailStationReference.id, RailStationReference.identity_key, RailStationReference.rail_operator_name,
                   RailStationReference.operating_line_name, RailStationReference.station_name,
                   ).where(RailStationReference.source == KRIC_FILE_SOURCE)
    members = set(head.member_ids or ()) if head is not None else None
    return unique_station_keys(
        (row.identity_key, row.rail_operator_name, row.operating_line_name, row.station_name)
        for row in (await session.execute(query)).all() if members is None or row.id in members)


class RailAmenityCollectionService:
    def __init__(
        self, settings: Settings, *, client_factory: Callable[..., Any] = KricFileClient, store_factory: Callable[[], Any] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings, self.client_factory, self.sleep = settings, client_factory, sleep
        self.store_factory = store_factory or self._store

    def _store(self) -> RustfsObjectStore:
        if not self.settings.rustfs_is_configured:
            raise RuntimeError("RustFS configuration is required for enabled rail amenity collection")
        assert self.settings.rustfs_endpoint_url is not None
        assert self.settings.rustfs_access_key_id is not None
        assert self.settings.rustfs_secret_access_key is not None
        return RustfsObjectStore.from_s3_compatible_settings(
            endpoint_url=self.settings.rustfs_endpoint_url,
            bucket=self.settings.rustfs_bucket,
            access_key_id=self.settings.rustfs_access_key_id,
            secret_access_key=self.settings.rustfs_secret_access_key,
            region_name=self.settings.rustfs_region_name,
            prefix=self.settings.rustfs_raw_prefix,
            allow_insecure_http=self.settings.rustfs_allow_insecure_http,
        )

    async def collect(self, session: AsyncSession) -> dict[str, Any]:
        if not self.settings.rail_reference_collection_enabled:
            return {"status": "skipped", "reason": "rail reference collection is disabled"}
        # 역 목록이나 별칭이 바뀌었을 수 있어 파일을 받지 않는 날에도 연결을 다시 맞춘다.
        relinked = await self._relink(session)
        due = await self._due(session)
        if not due:
            return {"status": "skipped", "reason": "no amenity file is due", "relinked_station_count": relinked}
        return {**await self._collect(session, due), "relinked_station_count": relinked}

    async def _relink(self, session: AsyncSession) -> int:
        names = await published_station_names(session)
        changed = 0
        if names:  # 역 목록이 비면 연결을 지우지 않는다.
            for row in (await session.scalars(select(RailAmenityStation))).all():
                # 저장된 이름은 이미 정리한 값이라 별칭이 늘어도 다시 정리할 수 있다.
                identity_key = names.get(amenity_station_key(row.operator_name, row.line_name, row.station_name))
                if row.identity_key != identity_key:
                    row.identity_key, changed = identity_key, changed + 1
            if changed:
                await session.flush()
                counts = dict((await session.execute(
                    select(RailAmenityStation.dataset_id, func.count()).where(RailAmenityStation.identity_key.is_(None))
                    .group_by(RailAmenityStation.dataset_id))).tuples().all())
                for file in (await session.scalars(select(RailAmenityFile).where(RailAmenityFile.collected_at.is_not(None)))).all():
                    file.unlinked_count = counts.get(file.dataset_id, 0)
        await session.commit()
        return changed

    async def _due(self, session: AsyncSession) -> list[int]:
        saved = {row.dataset_id: row for row in (await session.scalars(select(RailAmenityFile))).all()}
        now, due = now_utc(), []
        for dataset_id in STATION_AMENITY_DATASETS:
            row = saved.get(dataset_id)
            if row is not None and row.parser_revision == PARSER_REVISION:
                # 게시하지 못한 파일은 그달의 남은 날에 다시 본다. 내용이 이상한 파일은 수정일이 그대로면 받지 않고 실패만 이어 간다.
                # 다음 확인이 반년 뒤라, 한 번 실패하고 조용히 끝나면 아무도 모른다.
                if now - aware(row.checked_at) < (CHECK_AFTER if row.outcome in {"stored", "unchanged"} else RETRY_AFTER):
                    continue
            due.append(dataset_id)
        await session.commit()
        return due

    async def _collect(self, session: AsyncSession, due: list[int]) -> dict[str, Any]:
        run = CollectionRun(started_at=now_utc(), status="running", trigger=TRIGGER)
        session.add(run)
        await session.commit()
        run_id, secrets = run.id, provider_secrets(self.settings)
        files: dict[str, dict[str, Any]] = {}
        drift = None
        try:
            async with self.store_factory() as store, self.client_factory(timeout=self.settings.api_timeout_seconds) as client:
                for index, dataset_id in enumerate(due):
                    if index:
                        await self.sleep(REQUEST_INTERVAL_SECONDS)
                    code = STATION_AMENITY_DATASETS[dataset_id].code
                    receipt = {"collection_run_id": run_id, "source": SOURCE, "endpoint": f"rips/dataset/{dataset_id}",
                               "request_params_json": {"dataset_id": dataset_id}}
                    row = await session.get(RailAmenityFile, dataset_id)
                    if row is None:
                        row = RailAmenityFile(dataset_id=dataset_id, amenity_code=code)
                        session.add(row)
                    same_parser = row.parser_revision == PARSER_REVISION
                    previous_error = row.error
                    row.checked_at, row.outcome, row.error, row.parser_revision = now_utc(), "pending", None, PARSER_REVISION
                    known, rejected = (row.modified_on, row.rejected_modified_on) if same_parser else (None, None)
                    row.rejected_modified_on = rejected
                    await session.commit()
                    modified: date | None = None
                    try:
                        info: KricFileDatasetInfo = await client.get_dataset_info(dataset_id=dataset_id)
                        modified = info.modified_on
                        if modified == known:
                            row.outcome, row.rejected_modified_on = "unchanged", None
                            files[code] = {"outcome": "unchanged"}
                        elif modified == rejected:
                            # 게시하지 않은 파일이 그대로다. 다시 받지 않고 이유만 이어서 알린다.
                            raise AmenityFileRejected(previous_error or ROW_DROP)
                        else:
                            await self.sleep(REQUEST_INTERVAL_SECONDS)
                            download = await client.download_dataset(dataset_id=dataset_id)
                            # 큰 파일을 읽는 동안 event loop를 막지 않는다.
                            parsed = await asyncio.to_thread(client.parse_station_amenities, download)
                            content = build_copy(parsed, content=download.content, modified_on=modified)
                            copy = read_copy(content)
                            source = copy["source"]
                            files[code] = await self._publish(session, row, copy, modified)
                            files[code]["rows_without_station"] = parsed.rows_without_station
                            # 읽지 않은 뒤 시트에만 있는 행 수. None은 그 시트를 읽지 못해 모른다는 뜻이라 0으로 바꾸지 않는다.
                            files[code]["rows_only_in_other_sheets"] = parsed.rows_only_in_other_sheets
                            # 게시할 수 있는 파일만 보관한다. 보관에 실패하면 게시도 되돌린다.
                            stored = await store.put_bytes(
                                object_key=store.prefixed_key("kric", "station-amenities", str(dataset_id),
                                                              f"{source['sha256']}-r{PARSER_REVISION}.json"),
                                body=content, content_type="application/json")
                            session.add(RawApiResponse(
                                **receipt, status_code=200, received_at=now_utc(), parse_status="success",
                                body_text=json.dumps({"object_key": stored.object_key, "source_sha256": source["sha256"],
                                                      "source_byte_size": source["byte_size"], "modified_on": modified.isoformat(),
                                                      **files[code]})))
                    except (KricNetworkError, KricServerError, KricRateLimitError, AmenityFileRejected) as exc:
                        await session.rollback()
                        changed = run_error_message(exc, secrets=secrets) if is_schema_drift_error(exc) else None
                        drift = drift or changed
                        row = await session.get(RailAmenityFile, dataset_id)
                        row.outcome = "error"
                        row.error = str(exc) if isinstance(exc, AmenityFileRejected) else type(exc).__name__
                        if changed or isinstance(exc, AmenityFileRejected):
                            row.rejected_modified_on = modified
                        files[code] = {"outcome": "error", "error": row.error}
                        session.add(RawApiResponse(
                            **receipt, status_code=0, received_at=now_utc(),
                            parse_status="schema_drift" if changed else "error", parse_error=changed or row.error,
                            body_text=json.dumps({"error_type": type(exc).__name__,
                                                  "modified_on": modified.isoformat() if modified else None})))
                        if isinstance(exc, KricRateLimitError):
                            await session.commit()
                            break
                    await session.commit()
            failed = [code for code, item in files.items() if item["outcome"] == "error"]
            increased = [code for code, item in files.items() if item.get("unlinked_increased")]
            run = await session.get(CollectionRun, run_id)
            run.status = "failed" if len(failed) == len(files) else "partial" if failed or increased else "success"
            run.error_message = drift or (json.dumps({"failed": failed, "unlinked_increased": increased})
                                          if failed or increased else None)
            run.finished_at = now_utc()
            await session.commit()
        except (Exception, asyncio.CancelledError) as exc:
            await session.rollback()
            run = await session.get(CollectionRun, run_id)
            if run is not None:
                run.status, run.finished_at, run.error_message = "failed", now_utc(), run_error_message(exc, secrets=secrets)
                await session.commit()
            if isinstance(exc, asyncio.CancelledError):
                raise asyncio.CancelledError() from None
            raise RuntimeError(f"rail amenity collection failed: {type(exc).__name__}") from None
        outcomes = [item["outcome"] for item in files.values()]
        return {"status": run.status, "run_id": run_id, "files": files,
                **{f"{name}_file_count": outcomes.count(name) for name in ("stored", "unchanged", "error")},
                "unlinked_station_count": sum(item.get("unlinked", 0) for item in files.values()),
                "unlinked_increased": ",".join(increased),
                **({"error_code": SOURCE_SCHEMA_DRIFT} if drift else {})}

    async def _publish(self, session: AsyncSession, row: RailAmenityFile, copy: dict[str, Any], modified: date) -> dict[str, Any]:
        """새 파일로 한 번에 바꾼다. 행이 없거나 크게 줄면 `AmenityFileRejected`를 내고 옛 자료를 그대로 둔다."""
        # 행 수는 없어진 시설을 빼기 전의 것이다. 참고사항만 늘어난 파일을 줄어든 파일로 보지 않는다.
        rows, row_count = copy["rows"], copy["source"]["row_count"]
        previous_rows, previous_unlinked = row.row_count, row.unlinked_count
        if not rows or check_snapshot_shrink(previous_rows, row_count, min_previous=1, max_drop_ratio=MAX_DROP_RATIO).below_floor:
            logger.warning("편의시설 파일 %s의 행이 %s에서 %s로 줄어 게시하지 않습니다.", row.dataset_id, previous_rows, row_count)
            raise AmenityFileRejected(ROW_DROP)
        grouped: dict[StationName, list[dict[str, Any]]] = {}
        for entry in rows:
            grouped.setdefault(
                amenity_station_key(entry["operator_name"], entry["line_name"], entry["station_name"]), []).append(entry["item"])
        names = await published_station_names(session)
        await session.execute(delete(RailAmenityStation).where(RailAmenityStation.dataset_id == row.dataset_id))
        unlinked = 0
        for key, items in grouped.items():
            identity_key = names.get(key)
            unlinked += identity_key is None
            session.add(RailAmenityStation(
                dataset_id=row.dataset_id, operator_name=key[0], line_name=key[1], station_name=key[2], identity_key=identity_key,
                reference_date=min((date.fromisoformat(item["reference_date"]) for item in items if item["reference_date"]),
                                   default=None),
                items_json=items))
        row.outcome, row.collected_at, row.modified_on, row.rejected_modified_on = "stored", now_utc(), modified, None
        row.row_count, row.unlinked_count = row_count, unlinked
        return {"outcome": "stored", "rows": row_count, "stations": len(grouped), "unlinked": unlinked,
                "removed_facilities": copy["removed_facility_count"],
                "previous_rows": previous_rows,
                "unlinked_increased": previous_unlinked is not None and unlinked > previous_unlinked + UNLINKED_INCREASE_ALERT}
