"""관리자 저장 로그와 요청 타임라인. 조회 대상은 Transport의 운영 기록으로 한정한다."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import asyncpg
from kortravelcommon.ops.cursor import query_fingerprint
from kortravelcommon.ops.models import OpsPageMeta, OpsSourceStatus
from kortravelcommon.ops.redaction import redact_text
from kortravelcommon.ops.request_id import is_valid_request_id
from sqlalchemy.exc import SQLAlchemyError

from app.core.ops_actions import OpsError
from app.core.ops_console import scrub
from app.core.ops_models import ConsoleLogs, OpsLogRecord, OpsTimeline, OpsTimelineItem, TimelineHttp
from app.core.ops_reads import LEVELS, OpsReads

Source = Literal["all", "system", "run", "request", "audit"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
PERIODS = (15, 60, 1440)
_KIND = "transport.stored.logs.v2"
_ORDER = "at DESC, source DESC, log_id DESC"
_AFTER = "(at, source, log_id) < (:after_at, :after_source, :after_id)"
_SEARCH_FIELDS = ("message", "logger", "event", "request_id", "run_id")
_SEARCH_LIMIT = 10_000
_SEARCH_BATCH = 250
_READ_SECONDS = 25
_DB_ERRORS = (SQLAlchemyError, asyncpg.PostgresError, OSError)

# 원본 본문, detail, client, actor, 감사 사유, 외부 호출 URL은 조회하지 않는다.
_LOG = """
SELECT at, log_id, CASE WHEN nullif(run_id, '') IS NULL THEN 'system' ELSE 'run' END AS source,
       level, logger, event, message, request_id, nullif(run_id, '') AS run_id
FROM ops_console.ops_log WHERE at BETWEEN :start_at AND :anchor
"""
_REQUEST = """
SELECT at, request_log_id AS log_id, 'request' AS source,
       CASE WHEN status >= 500 THEN 'ERROR' ELSE 'INFO' END AS level,
       NULL::text AS logger, error_code AS event, concat_ws(' ', method, split_part(route, '?', 1), status) AS message,
       request_id, NULL::text AS run_id
FROM ops_console.ops_request_log WHERE at BETWEEN :start_at AND :anchor
"""
_AUDIT = """
SELECT created_at AS at, action_id::text AS log_id, 'audit' AS source, 'INFO' AS level,
       NULL::text AS logger, reason_code AS event, concat_ws(' ', action, target_id, coalesce(result, '-')) AS message,
       request_id, NULL::text AS run_id
FROM ops_console.ops_action WHERE actor = :actor AND created_at BETWEEN :start_at AND :anchor
"""
_TIMELINE = {
    "request": """
        SELECT at, 'request' AS kind, request_log_id AS ref, method || ' ' || split_part(route, '?', 1) AS summary,
               CASE WHEN status >= 500 THEN 'ERROR' ELSE 'INFO' END AS level,
               method, split_part(route, '?', 1) AS route, status, duration_ms
        FROM ops_console.ops_request_log WHERE request_id = :rid""",
    "call": """
        SELECT started_at AS at, 'call' AS kind, call_id AS ref, method || ' ' || target AS summary,
               CASE WHEN status IS NULL OR status >= 500 THEN 'ERROR' ELSE 'INFO' END AS level,
               NULL::text AS method, NULL::text AS route, NULL::int AS status, NULL::int AS duration_ms
        FROM ops_console.ops_call_log WHERE request_id = :rid""",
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


def _display(value: str) -> str:
    # 저장 시점 이후 바뀐 가림 규칙도 적용한다. URL 쿼리에서 위치·검색어가 새지 않게 한다.
    return scrub(redact_text(re.sub(r"(?<!\S)([^\s/?]*/[^\s?]*)\?\S+", r"\1?[REDACTED]", value)))


async def _combined(reads: OpsReads, branches: dict[str, str], order: str, params: dict[str, Any],
                    app: str, deadline: float) -> tuple[list[dict[str, Any]], list[OpsSourceStatus]]:
    """정상 경로는 한 문장이다. 한 표가 불가하면 나머지 표만 같은 조건으로 다시 읽는다."""
    def query(parts: list[str]) -> str:
        union = " UNION ALL ".join(f"({sql} ORDER BY {order} LIMIT :take)" for sql in parts)
        return f"SELECT * FROM ({union}) AS combined ORDER BY {order} LIMIT :take"

    failed = []
    try:
        # BFF의 30초 제한 전에 오류 응답을 보낸다. 클라이언트의 취소는 그대로 전달한다.
        async with asyncio.timeout_at(deadline):
            try:
                rows = await reads.rows(query(list(branches.values())), params)
            except _DB_ERRORS:
                if len(branches) == 1:
                    raise
                # 분리 조회도 DB의 정렬·collation으로 합친다. 원문 예외를 응답하지 않는다.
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
                rows = await reads.rows(query(available), params)
    except _DB_ERRORS as exc:
        raise OpsError(503, "LOG_STORE_UNAVAILABLE") from exc
    now = datetime.now(UTC)
    sources = [OpsSourceStatus(name=app, checked_at=now, status="ok")]
    sources.extend(OpsSourceStatus(name=name, checked_at=now, status="unavailable", reason="LOG_STORE_UNAVAILABLE")
                   for name in failed)
    return rows, sources


async def stored_logs(
    reads: OpsReads, *, app: str, actor: str, source: Source, minutes: int,
    page_size: int, cursor: str | None, q: str | None, min_level: LogLevel | None,
) -> tuple[ConsoleLogs, OpsPageMeta, datetime, list[OpsSourceStatus]]:
    if minutes not in PERIODS or not 1 <= page_size <= 200 or "\x00" in (q or ""):
        raise OpsError(422, "BAD_FILTER")
    term = (q or "").strip()
    needle = term.casefold()
    fp = query_fingerprint(_ORDER, {
        "app": app, "actor": actor, "source": source, "minutes": minutes,
        "page_size": page_size, "q": term, "min_level": min_level,
    })
    # ops_log·ops_request_log에는 저장 순번이 없다. 발생 시각 상한을 고정하며
    # 이미 통과한 구간에 늦게 저장된 행은 첫 페이지를 새로 조회해야 보인다.
    anchor = datetime.now(UTC)
    conditions = ["level = ANY(CAST(:levels AS text[]))"]
    params: dict[str, Any] = {
        "actor": actor, "levels": list(LEVELS[LEVELS.index(min_level or "DEBUG"):]),
    }
    if cursor is not None:
        try:
            key = reads.decode(cursor, kind=_KIND, fingerprint=fp)
            if not isinstance(key, list) or len(key) not in (1, 4):
                raise ValueError
            anchor = datetime.fromisoformat(key[0])
            if anchor.tzinfo is None:
                raise ValueError
            if len(key) == 4:
                at = datetime.fromisoformat(key[1])
                if (at.tzinfo is None or not anchor - timedelta(minutes=minutes) <= at <= anchor
                        or key[2] not in ("system", "run", "request", "audit") or not isinstance(key[3], str)):
                    raise ValueError
                params.update(after_at=at, after_source=key[2], after_id=key[3])
                conditions.append(_AFTER)
        except (ValueError, TypeError, OverflowError, RecursionError) as exc:
            raise OpsError(422, "CURSOR_TAMPERED") from exc
    params.update(start_at=anchor - timedelta(minutes=minutes), anchor=anchor)
    branches = {}
    if source in ("all", "system", "run"):
        branches["log"] = _LOG
    if source in ("all", "request"):
        branches["request"] = _REQUEST
    if source in ("all", "audit"):
        branches["audit"] = _AUDIT
    if source != "all":
        conditions.append("source = :wanted")
        params["wanted"] = source
    # 검색어를 SQL에 넘기지 않는다. 원문 일치 수가 검사 한도·커서·상태로 드러나지 않도록
    # 권한·원천·수준·시간으로 고정한 후보만 읽고, 표시용 가림을 마친 다음 검색한다.
    items = []
    scanned = 0
    deadline = asyncio.get_running_loop().time() + _READ_SECONDS
    while True:
        batch = min(_SEARCH_BATCH, _SEARCH_LIMIT - scanned) if needle else page_size
        # 검색 시 다음 후보가 실제로 있을 때만 검사 한도 도달을 알린다.
        params["take"] = batch + 1
        where = " AND ".join(conditions)
        rows, sources = await _combined(
            reads, {k: f"SELECT * FROM ({sql}) AS records WHERE {where}" for k, sql in branches.items()},
            _ORDER, params, app, deadline,
        )
        candidates = rows[:batch] if needle else rows
        for row in candidates:
            for field in ("message", "logger", "event", "run_id"):
                if row[field] is not None:
                    row[field] = _display(row[field])
            if not is_valid_request_id(row["request_id"]):
                row["request_id"] = None
            if needle and not any(needle in row[k].casefold() for k in _SEARCH_FIELDS if row[k]):
                continue
            items.append(OpsLogRecord(app=app, **row))
            if len(items) > page_size:
                break
        if not needle or len(items) > page_size or len(rows) <= batch or any(s.status != "ok" for s in sources):
            break
        scanned += batch
        if scanned >= _SEARCH_LIMIT:
            sources[0] = OpsSourceStatus(name=app, checked_at=datetime.now(UTC), status="stale",
                                         reason="LOG_SEARCH_TRUNCATED")
            break
        last = rows[batch - 1]
        if _AFTER not in conditions:
            conditions.append(_AFTER)
        params.update(after_at=last["at"], after_source=last["source"], after_id=last["log_id"])
    first = [anchor.isoformat()]
    first_cursor = reads.cursor.encode(kind=_KIND, fingerprint=fp, key=first)
    next_cursor = None
    # 원천이 빠진 채로 경계를 전진시키면 복구 후 그 구간을 영영 건너뛴다.
    if len(items) > page_size and all(s.status == "ok" for s in sources):
        boundary = items[page_size - 1]
        next_cursor = reads.cursor.encode(kind=_KIND, fingerprint=fp, key=[
            *first, boundary.at.astimezone(UTC).isoformat(), boundary.source, boundary.log_id,
        ])
    return ConsoleLogs(items=items[:page_size], first_cursor=first_cursor), OpsPageMeta(
        page_size=page_size, next_cursor=next_cursor,
    ), anchor, sources


async def stored_timeline(reads: OpsReads, *, app: str, actor: str, request_id: str
                          ) -> tuple[OpsTimeline, list[OpsSourceStatus]]:
    rows, sources = await _combined(
        reads, _TIMELINE, "at, kind, ref", {"rid": request_id, "actor": actor, "take": 201}, app,
        asyncio.get_running_loop().time() + _READ_SECONDS,
    )
    if len(rows) > 200:
        sources[0] = OpsSourceStatus(name=app, checked_at=datetime.now(UTC), status="stale",
                                     reason="TIMELINE_TRUNCATED")
    requests = [row for row in rows if row["kind"] == "request"]
    http = None
    if len(requests) == 1 and all(s.status == "ok" for s in sources):
        hit = requests[0]
        http = TimelineHttp(method=_display(hit["method"]), route=_display(hit["route"]),
                            status=hit["status"], duration_ms=hit["duration_ms"])
    items = [
        OpsTimelineItem(app=app, at=row["at"], kind=row["kind"], level=row["level"],
                        ref=request_id if row["kind"] == "request" else row["ref"],
                        summary=_display(row["summary"]))
        for row in rows[:200]
    ]
    return OpsTimeline(request_id=request_id, items=items, http=http), sources
