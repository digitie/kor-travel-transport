"""관리자 저장 로그와 요청 타임라인. 조회 대상은 Transport의 운영 기록으로 한정한다."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal

import asyncpg
from kortravelcommon.ops.cursor import CursorCodec, CursorTampered, query_fingerprint
from kortravelcommon.ops.log_query import LogQuery, LogQueryEngine
from kortravelcommon.ops.models import LogLevel, OpsLogRecord, OpsPageMeta, OpsSourceStatus
from kortravelcommon.ops.redaction import redact_text
from kortravelcommon.ops.request_id import is_valid_request_id
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.ops_actions import OpsError
from app.core.ops_console import scrub
from app.core.ops_models import ConsoleLogs, OpsTimeline
from app.core.ops_reads import CALL_TARGET, REQUEST_ROUTE, OpsReads

Source = Literal["all", "system", "run", "request", "audit"]
PERIODS = (15, 60, 1440)
_SEARCH_LIMIT = 10_000
_READ_SECONDS = 25
_DB_ERRORS = (SQLAlchemyError, asyncpg.PostgresError, OSError)

# 원본 본문, detail, client, actor, 감사 사유, 외부 호출 URL은 조회하지 않는다.
_LOG = """
SELECT at, log_id, CASE WHEN nullif(run_id, '') IS NULL THEN 'system' ELSE 'run' END AS source,
       level, logger, event, message, request_id, nullif(run_id, '') AS run_id
FROM ops_console.ops_log
"""
_REQUEST = f"""
SELECT at, request_log_id AS log_id, 'request' AS source,
       CASE WHEN status >= 500 THEN 'ERROR' ELSE 'INFO' END AS level,
       NULL::text AS logger, error_code AS event, concat_ws(' ', method, {REQUEST_ROUTE}, status) AS message,
       request_id, NULL::text AS run_id
FROM ops_console.ops_request_log
"""
_AUDIT = """
SELECT created_at AS at, action_id::text AS log_id, 'audit' AS source, 'INFO' AS level,
       NULL::text AS logger, reason_code AS event, concat_ws(' ', action, target_id, coalesce(result, '-')) AS message,
       request_id, NULL::text AS run_id
FROM ops_console.ops_action WHERE actor = :actor
"""
_TIMELINE = {
    "request": f"""
        SELECT at, 'request' AS kind, request_log_id AS ref, method || ' ' || {REQUEST_ROUTE} AS summary,
               CASE WHEN status >= 500 THEN 'ERROR' ELSE 'INFO' END AS level,
               method, {REQUEST_ROUTE} AS route, status, duration_ms
        FROM ops_console.ops_request_log WHERE request_id = :rid""",
    "call": f"""
        SELECT started_at AS at, 'call' AS kind, call_id AS ref, method || ' ' || {CALL_TARGET} AS summary,
               CASE WHEN status IS NULL OR status >= 500 THEN 'ERROR' ELSE 'INFO' END AS level,
               NULL::text AS method, NULL::text AS route, NULL::int AS status, NULL::int AS duration_ms
        FROM ops_console.ops_call_log WHERE request_id = :rid AND direction = 'outbound'""",
    "log": """
        SELECT at, 'log' AS kind, log_id AS ref, message AS summary, level,
               NULL::text AS method, NULL::text AS route, NULL::int AS status, NULL::int AS duration_ms
        FROM ops_console.ops_log WHERE request_id = :rid""",
    "action": """
        SELECT created_at AS at, 'action' AS kind, action_id::text AS ref,
               action || ' ' || coalesce(result, 'in_progress') AS summary, 'INFO' AS level,
               NULL::text AS method, NULL::text AS route, NULL::int AS status, NULL::int AS duration_ms
        FROM ops_console.ops_action
        WHERE actor = :actor AND (request_id = :rid OR recovered_request_id = :rid OR resolved_request_id = :rid)""",
}


# 같은 시각에 서로 다른 표의 ID가 같아도 공용 엔진의 (at, log_id)는 유일해야 한다.
# 정렬용 접두사는 응답에서 제거한다. 긴 비표준 ID는 커서 두 위치의 길이 제한을 지킨다.
_ROWS = """
SELECT at, (source || ':' || CASE WHEN log_id ~ '^[a-zA-Z0-9_.-]{{1,248}}$' THEN log_id
        ELSE '~' || encode(sha256(convert_to(log_id, 'UTF8')), 'hex') END) COLLATE "C" AS log_id,
       source, level, logger, event, message, request_id, run_id
FROM ({union}) AS stored
"""


def _display(value: str) -> str:
    return _extra(redact_text(value))


def _extra(value: str) -> str:
    # 공용 가림 뒤에도 URL 쿼리·fragment의 위치·검색어와 앱 설정값을 제거한다.
    return scrub(re.sub(r"(?<!\S)([^\s/?]*/[^\s?#]*)[?#]\S+", r"\1?[REDACTED]", value))


class _TransportQuery(LogQueryEngine):
    def _record(self, row: Any, app: str) -> OpsLogRecord:
        # 공용 엔진은 식별자에 redact_extra를 적용하지 않는다. 검색 전에 판정한다.
        item = super()._record(row, app)
        if not is_valid_request_id(item.request_id):
            item.request_id = None
        if item.run_id:
            item.run_id = _display(item.run_id)
        return item


class _LogCursor:
    """공용 필터 지문을 앱·주체에 묶고 최초 조회 시각을 meta.generated_at에 전달한다."""

    def __init__(self, codec: CursorCodec, app: str, actor: str):
        self.codec = codec
        self.scope = {"app": app, "actor": actor}
        self.anchor: datetime

    def encode(self, *, kind: str, fingerprint: str, key: dict[str, Any]) -> str:
        self.anchor = datetime.fromisoformat(key["anchor"])
        return self.codec.encode(kind=kind, fingerprint=query_fingerprint(fingerprint, self.scope), key=key)

    def decode(self, cursor: str, *, kind: str, fingerprint: str) -> Any:
        return self.codec.decode(cursor, kind=kind, fingerprint=query_fingerprint(fingerprint, self.scope))


class _Store:
    """공용 SELECT에 본인 감사 기록의 바인딩을 추가한다. 요청마다 별도로 만든다."""

    def __init__(self, reads: OpsReads, actor: str):
        self.reads = reads
        self.actor = actor
        self.truncated = False
        self.conn: AsyncConnection

    @asynccontextmanager
    async def connect(self):
        async with self.reads.engine.connect() as self.conn:
            yield self

    async def execute(self, sql, params):
        return await self.conn.execute(sql, {**params, "actor": self.actor})

    @asynccontextmanager
    async def stream(self, sql, params):
        # 공용 엔진은 초과 시 결과 전체를 폐기한다. Transport는 기존처럼 검사한
        # 구간의 일치 행을 유지하고 다음 후보가 실제 있을 때만 부분 결과로 표시한다.
        async with self.conn.stream(sql, {**params, "actor": self.actor}) as rows:
            async def bounded() -> AsyncIterator[Any]:
                scanned = 0
                async for row in rows:
                    if scanned == _SEARCH_LIMIT:
                        self.truncated = True
                        break
                    scanned += 1
                    yield row
            yield bounded()


async def _combined(reads: OpsReads, branches: dict[str, str], params: dict[str, Any],
                    app: str, read: Callable[[str], Awaitable[Any]]) -> tuple[Any, list[OpsSourceStatus]]:
    """정상 경로는 한 문장이다. 한 표가 불가하면 나머지 표만 같은 조건으로 다시 읽는다."""
    failed = []
    try:
        async with asyncio.timeout(_READ_SECONDS):
            try:
                data = await read(" UNION ALL ".join(branches.values()))
            except _DB_ERRORS:
                if len(branches) == 1:
                    raise
                available = []
                for name, sql in branches.items():
                    try:
                        await reads.rows(f"SELECT * FROM ({sql}) AS probe LIMIT 0", params)
                    except _DB_ERRORS:
                        failed.append(name)
                    else:
                        available.append(sql)
                if not available or not failed:
                    raise
                data = await read(" UNION ALL ".join(available))
    except _DB_ERRORS as exc:
        raise OpsError(503, "LOG_STORE_UNAVAILABLE") from exc
    now = datetime.now(UTC)
    sources = [OpsSourceStatus(name=app, checked_at=now, status="ok")]
    sources.extend(OpsSourceStatus(name=name, checked_at=now, status="unavailable", reason="LOG_STORE_UNAVAILABLE")
                   for name in failed)
    return data, sources


async def stored_logs(
    reads: OpsReads, *, app: str, actor: str, source: Source, minutes: int,
    page_size: int, cursor: str | None, q: str | None, min_level: LogLevel | None,
) -> tuple[ConsoleLogs, OpsPageMeta, datetime, list[OpsSourceStatus]]:
    try:
        query = LogQuery(source=source, minutes=minutes, page_size=page_size, cursor=cursor,
                         q=q or "", min_level=min_level or "DEBUG")
    except ValidationError as exc:
        raise OpsError(422, "BAD_FILTER") from exc
    branches = {}
    if source in ("all", "system", "run"):
        branches["log"] = _LOG
    if source in ("all", "request"):
        branches["request"] = _REQUEST
    if source in ("all", "audit"):
        branches["audit"] = _AUDIT
    codec = _LogCursor(reads.cursor, app, actor)
    store = _Store(reads, actor)

    async def load(union: str):
        engine = _TransportQuery(rows_sql=_ROWS.format(union=union), timeline_sql="", include_totals=False,
                                 search_window=_SEARCH_LIMIT, redact_extra=_extra)
        return await engine.read_logs(store, app, codec, query)

    try:
        (data, page), sources = await _combined(reads, branches, {"actor": actor}, app, load)
    except (CursorTampered, RecursionError) as exc:
        raise OpsError(422, "CURSOR_TAMPERED") from exc
    if store.truncated:
        sources[0] = OpsSourceStatus(name=app, checked_at=datetime.now(UTC), status="stale",
                                     reason="LOG_SEARCH_TRUNCATED")
    # 빠진 원천이 복구됐을 때 그 구간을 건너뛰지 않게 한다.
    if store.truncated or len(sources) > 1:
        page["next_cursor"] = None
    for item in data.items:
        item.log_id = item.log_id.partition(":")[2]
    return (ConsoleLogs.model_validate(data.model_dump(exclude_none=True)), OpsPageMeta(**page),
            codec.anchor, sources)


async def stored_timeline(reads: OpsReads, *, app: str, actor: str, request_id: str
                          ) -> tuple[OpsTimeline, list[OpsSourceStatus]]:
    async def load(union: str):
        engine = LogQueryEngine(rows_sql="", timeline_sql=union, timeline_limit=200, redact_extra=_extra)
        return await engine.read_timeline(_Store(reads, actor), app, request_id)

    (data, truncated), sources = await _combined(
        reads, _TIMELINE, {"rid": request_id, "actor": actor}, app, load,
    )
    if truncated:
        sources[0] = OpsSourceStatus(name=app, checked_at=datetime.now(UTC), status="stale",
                                     reason="TIMELINE_TRUNCATED")
    if len(sources) > 1:
        data.http = None
    return OpsTimeline.model_validate(data.model_dump(exclude_none=True)), sources
