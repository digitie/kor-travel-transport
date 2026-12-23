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
from datetime import date, datetime, timedelta
from typing import Any

from kortravelcommon.snapshot_shrink import check_snapshot_shrink
from kric import (
    STATION_AMENITY_DATASETS, KricFileClient, KricFileDatasetInfo, KricNetworkError, KricRateLimitError, KricSchemaDriftError,
    KricServerError, RustfsObjectStore,
)
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.time_utils import SEOUL_TZ, now_utc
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
#: 확인 기간(KST). 일정 `20 4 2-8 1,7 *`과 같다. 이 기간에는 날마다 수정일을 보고, 기간 안에 새 파일을 받은 자료는 더 보지 않는다.
#: 포털이 기간 중간에 파일을 올려도 반년을 기다리지 않는다. 기간 밖에 손으로 받은 자료는 다음 기간을 건너뛰게 하지 않는다.
WINDOW_MONTHS, WINDOW_DAYS = (1, 7), range(2, 9)
#: 같은 날 다시 돌리면 확인한 파일은 부르지 않는다. 실행 시각이 흔들려 24시간보다 짧게 둔다.
RECHECK_AFTER = timedelta(hours=20)
#: 파일 사이의 쉬는 시간.
REQUEST_INTERVAL_SECONDS = 5
#: 새 파일의 행이 이 비율보다 많이 줄면 게시하지 않는다.
MAX_DROP_RATIO = 0.2
#: 못 이은 파일 역이 전보다 이만큼 넘게 늘면 게시하되 실행을 `partial`로 끝내 드러낸다.
UNLINKED_INCREASE_ALERT = 10
#: 읽는 방법이나 저장 항목을 바꾸면 올린다. 수정일이 같은 파일도 다시 받아 읽는다.
PARSER_REVISION = 1
ROW_DROP = "ROW_COUNT_DROP"


def _count_unknown_headers(exc: KricSchemaDriftError) -> KricSchemaDriftError:
    """모르는 열 이름은 개수만 남긴다. 제목 줄이 밀리면 그 자리에 자료 값(이름, 전화번호)이 올 수 있다."""
    if not exc.unexpected_keys:
        return exc
    return KricSchemaDriftError(exc.endpoint, exc.missing_fields, (f"{len(exc.unexpected_keys)}개",), unverified_fields=exc.unverified_fields)


def _hide_unknown_headers(record: logging.LogRecord) -> bool:
    """라이브러리가 파일의 열이 바뀌었을 때 남기는 경고에서도 모르는 열 이름을 뺀다. API 응답의 필드 이름은 그대로 둔다."""
    if isinstance(record.args, tuple):
        record.args = tuple(_count_unknown_headers(value) if isinstance(value, KricSchemaDriftError) and value.endpoint.startswith("KRIC dataset")
                            else value for value in record.args)
    return True


# python-kric-api가 이 경고를 남기는 logger. 파일은 다른 thread에서 읽으므로 읽는 동안만 붙였다 떼지 않는다.
logging.getLogger("kric").addFilter(_hide_unknown_headers)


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


async def relink_amenity_stations(session: AsyncSession) -> int:
    """저장한 편의시설 역을 지금 역 목록에 다시 잇는다. DB만 읽는다. 역 파일을 새로 받은 뒤와 편의시설 수집을 시작할 때 부른다."""
    names = await published_station_names(session)
    if not names:  # 역 목록이 비면 연결을 지우지 않는다.
        await session.commit()
        return 0
    station = RailAmenityStation
    changed = [
        {"dataset_id": row.dataset_id, "operator_name": row.operator_name, "line_name": row.line_name, "station_name": row.station_name,
         "identity_key": identity_key}
        for row in (await session.execute(select(
            station.dataset_id, station.operator_name, station.line_name, station.station_name, station.identity_key))).all()
        # 저장된 이름은 이미 정리한 값이라 별칭이 늘어도 다시 정리할 수 있다.
        if row.identity_key != (identity_key := names.get(amenity_station_key(row.operator_name, row.line_name, row.station_name)))]
    if changed:
        await session.execute(update(station), changed)
        counts = dict((await session.execute(
            select(station.dataset_id, func.count()).where(station.identity_key.is_(None)).group_by(station.dataset_id))).tuples().all())
        for file in (await session.scalars(select(RailAmenityFile).where(RailAmenityFile.collected_at.is_not(None)))).all():
            file.unlinked_count = counts.get(file.dataset_id, 0)
    await session.commit()
    return len(changed)


def window_start(now: datetime) -> datetime | None:
    """지금이 확인 기간이면 그 시작(KST 자정)."""
    local = now.astimezone(SEOUL_TZ)
    if local.month not in WINDOW_MONTHS or local.day not in WINDOW_DAYS:
        return None
    return local.replace(day=WINDOW_DAYS[0], hour=0, minute=0, second=0, microsecond=0)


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
        relinked = await relink_amenity_stations(session)
        due = await self._due(session)
        if not due:
            return {"status": "skipped", "reason": "no amenity file is due", "relinked_station_count": relinked}
        return {**await self._collect(session, due), "relinked_station_count": relinked}

    async def _due(self, session: AsyncSession) -> list[int]:
        saved = {row.dataset_id: row for row in (await session.scalars(select(RailAmenityFile))).all()}
        now, due = now_utc(), []
        start = window_start(now)
        for dataset_id in STATION_AMENITY_DATASETS:
            row = saved.get(dataset_id)
            if row is not None and row.parser_revision == PARSER_REVISION:
                # 내용이 이상한 파일은 수정일이 그대로면 받지 않고 실패만 이어 간다. 다음 확인이 반년 뒤라 조용히 끝내지 않는다.
                received = (start is not None and row.outcome in {"stored", "unchanged"} and row.collected_at is not None
                            and aware(row.collected_at) >= start)
                if received or now - aware(row.checked_at) < RECHECK_AFTER:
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
                        row = RailAmenityFile(dataset_id=dataset_id, amenity_code=code, parser_revision=0)
                        session.add(row)
                    same_parser = row.parser_revision == PARSER_REVISION
                    previous_error = row.error
                    # 읽는 방법의 번호는 게시하거나 거절할 때만 적는다. 접속만 실패했는데 적으면 옛 방법으로 읽은 자료가 최신으로 보인다.
                    row.checked_at, row.outcome, row.error = now_utc(), "pending", None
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
                        safe = _count_unknown_headers(exc) if isinstance(exc, KricSchemaDriftError) else exc
                        changed = run_error_message(safe, secrets=secrets) if is_schema_drift_error(exc) else None
                        drift = drift or changed
                        row = await session.get(RailAmenityFile, dataset_id)
                        row.outcome = "error"
                        row.error = str(exc) if isinstance(exc, AmenityFileRejected) else type(exc).__name__
                        if changed or isinstance(exc, AmenityFileRejected):
                            row.rejected_modified_on, row.parser_revision = modified, PARSER_REVISION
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
        row.row_count, row.unlinked_count, row.parser_revision = row_count, unlinked, PARSER_REVISION
        return {"outcome": "stored", "rows": row_count, "stations": len(grouped), "unlinked": unlinked,
                "removed_facilities": copy["removed_facility_count"],
                "previous_rows": previous_rows,
                "unlinked_increased": previous_unlinked is not None and unlinked > previous_unlinked + UNLINKED_INCREASE_ALERT}
