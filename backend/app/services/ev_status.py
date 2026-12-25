"""전기차 충전기 상태를 5분마다 받는다. 쪽이 많은 날에는 8분까지 늘린다.

API 프로세스 안의 반복 작업이다. 여러 프로세스가 떠도 `ev_status_feed` 한 행의 임대를 얻은 곳만 받는다.
규칙과 까닭은 docs/design/ev-live-status.md에 있다. PostgreSQL에서만 돈다.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Iterable
from contextlib import suppress
from datetime import datetime, timedelta
from uuid import uuid4
from xml.etree import ElementTree

import httpx
from kortravelcommon.collection_spec import LoopRun, LoopState
from sqlalchemy import text

from app.core.time_utils import SEOUL_TZ, now_utc, serialize_utc
from app.services.ev_values import CHARGER_STATUS, STATION_ID, speed_level, valid_stamp

logger = logging.getLogger(__name__)

URL = "https://apis.data.go.kr/B552584/EvCharger/getChargerStatus"
#: 원천이 허락하는 가장 긴 범위(분). 이보다 오래된 변경은 상태 조회로 다시 받을 수 없다.
PERIOD_MINUTES = 10
PAGE_ROWS = 9999
MAX_PAGES = 9
#: 한 쪽은 2.2MB쯤이다. 잘못된 응답이 메모리를 채우지 않게 막는다.
MAX_PAGE_BYTES = 8 * 1024 * 1024
CHUNK_BYTES = 64 * 1024

INTERVAL = timedelta(minutes=5)
#: 쪽이 많아 하루 몫이 모자랄 때 1분씩 늘리는 끝. 더 늘리면 다시 부를 틈 없이 원천의 10분을 넘긴다.
MAX_INTERVAL = timedelta(minutes=8)
#: 앞 회차의 시작에서 이만큼 안에 시작해야 이어진다. 원천의 지연에 1분을 남긴다.
CONTIGUOUS = timedelta(minutes=9)
#: 이보다 오래 이어 받지 못하면 화면은 대기 수를 숨기고 경보가 울린다.
STALE_AFTER = timedelta(minutes=30)
ROUND_SECONDS = 110
#: 회차의 상한보다 길다. 프로세스가 죽어도 이 시간이 지나면 다른 프로세스가 받는다.
LEASE = timedelta(seconds=150)
#: 실패가 이어질 때 다시 부르기까지.
RETRY = (timedelta(seconds=30), timedelta(seconds=90), INTERVAL)
CHECK_SECONDS = 10
#: 앱의 하루 상한 900회(`ev_collection.reserve`)에서 전량 수집의 몫 60회를 남긴다.
DAILY_CALLS = 840
RUNS_KEPT = timedelta(days=7)

_RESULTS = {"ok": "success", "running": "running", "budget": "skipped", "interrupted": "skipped", "failed": "failure"}
_NOTES = {"budget": "하루 호출 몫을 다 써 자정까지 멈춤", "interrupted": "프로세스가 바뀌어 다시 받음",
          "failed": "제공처나 DB 오류로 다시 받음"}

_RECOUNT = """
    UPDATE ev_stations s SET slow_available = a.slow, fast_available = a.fast,
           rapid_available = a.rapid, unknown_available = a.unknown
    FROM (SELECT station_id, count(*) FILTER (WHERE status = '2' AND speed = 1) AS slow,
                 count(*) FILTER (WHERE status = '2' AND speed = 2) AS fast,
                 count(*) FILTER (WHERE status = '2' AND speed = 3) AS rapid,
                 count(*) FILTER (WHERE status = '2' AND speed = 0) AS unknown
          FROM ev_charger_status {where} GROUP BY station_id) a
    WHERE s.station_id = a.station_id
      AND (s.slow_available, s.fast_available, s.rapid_available, s.unknown_available)
          IS DISTINCT FROM (a.slow, a.fast, a.rapid, a.unknown)"""
_RECOUNT_CHANGED = _RECOUNT.format(where="WHERE station_id IN (SELECT station_id FROM changed_ev_chargers)")
_RECOUNT_SOME = _RECOUNT.format(where="WHERE station_id = ANY(CAST(:ids AS text[]))")


class LeaseLost(RuntimeError):
    """다른 프로세스가 이어받았다. 이 회차는 더 쓰지 않는다."""


class IncompletePages(ValueError):
    """전체 건수보다 덜 받았는데 빈 쪽이 왔다. 바뀐 것이 없는 회차(전체 0건)와 다르다."""


class BudgetSpent(RuntimeError):
    """상태 조회의 하루 몫을 다 썼다."""


def merge(known: dict, key, stamp: str, status: str | None) -> None:
    """더 늦은 상태를 남긴다. 같은 시각에 상태가 다르면 어느 쪽도 믿지 않는다."""
    old = known.get(key)
    if old is None or stamp > old[0]:
        known[key] = stamp, status
    elif stamp == old[0] and status != old[1]:
        known[key] = stamp, None


def _changes(rows: Iterable[tuple[str, str, str, str]]) -> dict:
    known: dict = {}
    for station, charger, stamp, status in rows:
        if not re.fullmatch(STATION_ID, station) or not re.fullmatch(STATION_ID, charger):
            raise ValueError("충전기 식별자 오류")
        if status and not re.fullmatch(CHARGER_STATUS, status):
            raise ValueError("충전기 상태 코드 오류")
        if stamp := valid_stamp(stamp):
            merge(known, (station, charger), stamp, status or None)
    return known


class _Page:
    """응답을 흘려 읽는다. 읽은 항목은 바로 버려 문서 전체를 메모리에 세우지 않는다."""

    def __init__(self) -> None:
        self._parser = ElementTree.XMLPullParser(("start", "end"))
        self._path: list = []
        self.head: dict[str, str] = {}
        self.rows: list[tuple[str, str, str, str]] = []

    def feed(self, chunk: bytes) -> None:
        self._parser.feed(chunk)
        for event, node in self._parser.read_events():
            if event == "start":
                self._path.append(node)
                continue
            self._path.pop()
            if node.tag == "item":
                self.rows.append(tuple(
                    (node.findtext(name) or "").strip() for name in ("statId", "chgerId", "statUpdDt", "stat")))
                if self._path:
                    self._path[-1].remove(node)
            elif node.tag in ("resultCode", "pageNo", "totalCount"):
                self.head[node.tag] = (node.text or "").strip()

    def finish(self, number: int) -> tuple[int, int, dict]:
        """(전체 건수, 이 쪽의 건수, 충전기마다 마지막 상태)"""
        self._parser.close()
        if self.head.get("resultCode") != "00" or self.head.get("pageNo") != str(number):
            raise ValueError("충전기 응답 오류")
        return int(self.head["totalCount"]), len(self.rows), _changes(self.rows)


async def fetch_pages(client: httpx.AsyncClient, key: str, reserve) -> AsyncIterator[dict]:
    """최근 10분에 바뀐 상태를 쪽마다 준다.

    받는 동안에도 목록이 바뀌므로 쪽마다 전체 건수가 달라도 끝까지 받는다. 그사이 밀려 빠진 것은 다음 회차의 겹친 5분이 메운다.
    """
    count = 0
    for number in range(1, MAX_PAGES + 1):
        await reserve()
        page, size = _Page(), 0
        params = {"serviceKey": key, "numOfRows": PAGE_ROWS, "pageNo": number, "period": PERIOD_MINUTES}
        async with client.stream("GET", URL, params=params) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes(CHUNK_BYTES):
                size += len(chunk)
                if size > MAX_PAGE_BYTES:
                    raise ValueError("충전기 응답이 너무 큼")
                await asyncio.to_thread(page.feed, chunk)
        total, rows, changes = await asyncio.to_thread(page.finish, number)
        del page
        count += rows
        yield changes
        if count >= total:
            return
        if not rows:
            raise IncompletePages
    raise ValueError("충전기 상태가 너무 많음")


async def reserve_call(factory, limit: int = DAILY_CALLS) -> int:
    """부르기 전에 하루 호출 수를 하나 올린다. 전량 수집과 같은 수를 센다."""
    day = now_utc().astimezone(SEOUL_TZ).date()
    async with factory.begin() as session:
        calls = await session.scalar(text(
            "INSERT INTO ev_daily_budget AS b (day, calls) VALUES (:day, 1)"
            " ON CONFLICT (day) DO UPDATE SET calls = b.calls + 1 WHERE b.calls < :limit RETURNING calls"),
            {"day": day, "limit": limit})
    if calls is None:
        raise BudgetSpent
    return calls


async def _claim(factory, owner: str) -> tuple[datetime, int] | None:
    """받을 때가 됐고 아무도 받고 있지 않으면 임대를 얻는다. (시작 시각, 기록 번호)를 준다."""
    async with factory.begin() as session:
        await session.execute(text("INSERT INTO ev_status_feed (id) VALUES (1) ON CONFLICT DO NOTHING"))
        # 전량을 아직 받지 않았으면 상태를 적을 곳이 없다.
        started = await session.scalar(text(
            "UPDATE ev_status_feed SET lease_owner = :owner, lease_until = now() + :lease"
            " WHERE id = 1 AND (lease_until IS NULL OR lease_until <= now()) AND (due_at IS NULL OR due_at <= now())"
            " AND EXISTS (SELECT 1 FROM ev_stations) RETURNING now()"), {"owner": owner, "lease": LEASE})
        if started is None:
            return None
        # 임대가 풀렸는데 끝난 기록이 없으면 그 프로세스가 도중에 죽은 것이다.
        await session.execute(text(
            "UPDATE ev_status_runs SET outcome = 'interrupted', finished_at = now() WHERE outcome = 'running'"))
        await session.execute(text("DELETE FROM ev_status_runs WHERE started_at < now() - CAST(:kept AS interval)"),
                              {"kept": RUNS_KEPT})
        run = await session.scalar(text(
            "INSERT INTO ev_status_runs (started_at, outcome) VALUES (now(), 'running') RETURNING id"))
        return started, run


async def _hold(session, owner: str):
    """임대를 확인하고 이 transaction이 끝날 때까지 잠근다. 전량 게시와 서로 기다린다."""
    await session.execute(text("SET LOCAL lock_timeout = '90s'"))
    row = (await session.execute(text(
        "SELECT status_received_at, contiguous_since, last_round_at, failures FROM ev_status_feed"
        " WHERE id = 1 AND lease_owner = :owner FOR UPDATE"), {"owner": owner})).one_or_none()
    if row is None:
        raise LeaseLost
    return row


async def _store(session, changes: dict) -> int:
    if not changes:
        return 0
    stations = (await session.scalars(text(
        """UPDATE ev_charger_status c
           SET updated = i.updated, status = CASE WHEN c.updated = i.updated THEN NULL ELSE i.status END
           FROM unnest(CAST(:stations AS text[]), CAST(:chargers AS text[]), CAST(:stamps AS text[]),
                       CAST(:statuses AS text[])) AS i(station_id, charger_id, updated, status)
           WHERE c.station_id = i.station_id AND c.charger_id = i.charger_id
             AND (c.updated IS NULL OR i.updated > c.updated
                  OR (i.updated = c.updated AND c.status IS DISTINCT FROM i.status AND c.status IS NOT NULL))
           RETURNING c.station_id"""),
        {"stations": [k[0] for k in changes], "chargers": [k[1] for k in changes],
         "stamps": [v[0] for v in changes.values()], "statuses": [v[1] for v in changes.values()]})).all()
    if stations:
        await session.execute(text(_RECOUNT_SOME), {"ids": sorted(set(stations))})
    return len(stations)


def _next_interval(started: datetime, pages: int, used: int) -> timedelta:
    """남은 하루를 지금의 쪽 수로 받아도 몫을 넘지 않는 가장 짧은 간격."""
    local = started.astimezone(SEOUL_TZ)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    interval = INTERVAL
    while interval < MAX_INTERVAL and used + pages * ((midnight - local) / interval) > DAILY_CALLS:
        interval += timedelta(minutes=1)
    return interval


async def _finish(session, run: int, outcome: str, *, calls=0, received=0, changed=0, error=None) -> None:
    await session.execute(text(
        "UPDATE ev_status_runs SET finished_at = clock_timestamp(), outcome = :outcome, calls = :calls,"
        " received = :received, changed = :changed, error = :error WHERE id = :run"),
        dict(run=run, outcome=outcome, calls=calls, received=received, changed=changed, error=error))


async def _release(factory, owner: str, run: int, due: datetime | None, failures: int, outcome: str, **counts) -> None:
    async with factory.begin() as session:
        await session.execute(text(
            "UPDATE ev_status_feed SET lease_owner = NULL, lease_until = NULL, due_at = :due, failures = :failures"
            " WHERE id = 1 AND lease_owner = :owner"), {"owner": owner, "due": due, "failures": failures})
        await _finish(session, run, outcome, **counts)


async def poll(factory, key: str, *, client: httpx.AsyncClient | None = None) -> str | None:
    """받을 때가 됐으면 한 회차를 받는다. 받지 않았으면 None, 받았으면 결과의 이름을 준다."""
    owner = str(uuid4())
    if (claim := await _claim(factory, owner)) is None:
        return None
    started, run = claim
    counts = {"calls": 0, "received": 0, "changed": 0}
    used = 0
    failures = 0

    async def reserve() -> None:
        nonlocal used
        used = await reserve_call(factory)
        counts["calls"] += 1

    try:
        async with asyncio.timeout(ROUND_SECONDS):
            async with client or httpx.AsyncClient(timeout=30, follow_redirects=False) as http:
                async for changes in fetch_pages(http, key, reserve):
                    async with factory.begin() as session:
                        failures = (await _hold(session, owner)).failures
                        if changed := await _store(session, changes):
                            # 뒤의 쪽이 실패해도 이 쪽은 남는다. 번호가 그대로면 ETag와 Valkey가 옛 답을 준다.
                            await session.execute(text("UPDATE ev_status_feed SET revision = revision + 1 WHERE id = 1"))
                            counts["changed"] += changed
                    counts["received"] += len(changes)
            async with factory.begin() as session:
                feed = await _hold(session, owner)
                joined = feed.last_round_at is not None and started - feed.last_round_at <= CONTIGUOUS
                whole = feed.status_received_at is not None and started - feed.status_received_at <= CONTIGUOUS
                await session.execute(text(
                    "UPDATE ev_status_feed SET revision = revision + 1, last_round_at = :started,"
                    " contiguous_since = :since, status_received_at = :received, due_at = :due, failures = 0,"
                    " lease_owner = NULL, lease_until = NULL WHERE id = 1"),
                    {"started": started, "since": feed.contiguous_since if joined else started,
                     "received": started if whole else feed.status_received_at,
                     "due": started + _next_interval(started, counts["calls"], used)})
                await _finish(session, run, "ok", **counts)
        return "ok"
    except asyncio.CancelledError:
        # 배포로 끝날 때다. 새 프로세스가 기다리지 않고 바로 이어받게 임대를 푼다.
        with suppress(Exception):
            async with asyncio.timeout(3):
                await asyncio.shield(_release(factory, owner, run, None, failures, "interrupted", **counts))
        raise
    except LeaseLost:
        logger.warning("ev_status lease lost")
        return "interrupted"
    except BudgetSpent:
        local = now_utc().astimezone(SEOUL_TZ)
        tomorrow = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        await _release(factory, owner, run, tomorrow, 0, "budget", **counts)
        logger.error("ev_status 하루 호출 몫을 다 써 내일까지 멈춘다")
        return "budget"
    except Exception as error:  # noqa: BLE001 - 주소에 키가 있어 종류만 남긴다.
        name = type(error).__name__
        failures = await _failures(factory) + 1
        due = now_utc() + RETRY[min(failures, len(RETRY)) - 1]
        await _release(factory, owner, run, due, failures, "failed", error=name[:64], **counts)
        logger.warning("ev_status failed error=%s failures=%s", name, failures)
        return "failed"


async def _failures(factory) -> int:
    async with factory() as session:
        return await session.scalar(text("SELECT failures FROM ev_status_feed WHERE id = 1")) or 0


async def keep_polling(factory, read_key) -> None:
    """취소될 때까지 때가 된 회차를 받는다. 어떤 실패도 API로 올리지 않는다."""
    # httpx INFO에는 serviceKey가 든 주소가 남는다.
    logging.getLogger("httpx").addFilter(_hide_status_url)
    try:
        while True:
            try:
                if key := (read_key() or "").strip():
                    await poll(factory, key)
            except Exception as error:  # noqa: BLE001 - DB가 돌아오면 이어서 받는다.
                logger.warning("ev_status check failed %s", type(error).__name__)
            await asyncio.sleep(CHECK_SECONDS)
    finally:
        logging.getLogger("httpx").removeFilter(_hide_status_url)


def _hide_status_url(record: logging.LogRecord) -> bool:
    return "EvCharger" not in record.getMessage()


#: 게시 전에 새 전량을 담아 두는 임시 표. 이 transaction에서만 보인다.
_STAGE = (
    "CREATE TEMP TABLE new_ev_stations (LIKE ev_stations INCLUDING DEFAULTS) ON COMMIT DROP",
    "CREATE TEMP TABLE new_ev_chargers (LIKE ev_charger_status) ON COMMIT DROP",
)
_STATION_COLUMNS = {
    "name": "text", "address": "text", "longitude": "float8", "latitude": "float8", "max_kw": "float8",
    "search_text": "text", "slow_total": "smallint", "fast_total": "smallint", "rapid_total": "smallint",
    "unknown_total": "smallint",
}
_CHARGER_CHANGED = """(n.speed <> c.speed OR n.updated > c.updated
             OR (c.updated IS NULL AND (n.updated, n.status) IS DISTINCT FROM (c.updated, c.status))
             OR (n.updated = c.updated AND n.status IS DISTINCT FROM c.status AND c.status IS NOT NULL))"""
#: 잠그기 전에 바뀐 행을 골라 둔다. 그사이 회차는 더 늦은 상태로만 바꾸므로, 여기서 빠진 행은 다시 볼 필요가 없다.
#: 행을 더하고 지우는 곳은 게시뿐이고, 게시끼리는 `lock_generation`이 한 줄로 세운다.
_COMPARE = (
    "CREATE UNIQUE INDEX ON new_ev_stations (station_id)",
    "CREATE UNIQUE INDEX ON new_ev_chargers (station_id, charger_id)",
    "ANALYZE new_ev_stations",
    "ANALYZE new_ev_chargers",
    """CREATE TEMP TABLE changed_ev_chargers ON COMMIT DROP AS
       SELECT n.*, c.station_id IS NULL AS added FROM new_ev_chargers n
       LEFT JOIN ev_charger_status c ON c.station_id = n.station_id AND c.charger_id = n.charger_id
       WHERE c.station_id IS NULL OR """ + _CHARGER_CHANGED,
    """CREATE TEMP TABLE gone_ev_chargers ON COMMIT DROP AS
       SELECT c.station_id, c.charger_id FROM ev_charger_status c WHERE NOT EXISTS (
         SELECT 1 FROM new_ev_chargers n WHERE n.station_id = c.station_id AND n.charger_id = c.charger_id)""",
    # 충전기만 빠진 충전소의 대기 수도 다시 센다.
    "INSERT INTO changed_ev_chargers (station_id, charger_id, speed, added)"
    " SELECT DISTINCT ON (station_id) station_id, '', 0, false FROM gone_ev_chargers",
    "CREATE TEMP TABLE changed_ev_stations ON COMMIT DROP AS"
    " SELECT n.*, s.station_id IS NULL AS added FROM new_ev_stations n"
    " LEFT JOIN ev_stations s ON s.station_id = n.station_id WHERE s.station_id IS NULL OR ("
    + ", ".join("s." + name for name in _STATION_COLUMNS) + ") IS DISTINCT FROM ("
    + ", ".join("n." + name for name in _STATION_COLUMNS) + ")",
    "ANALYZE changed_ev_chargers",
    "ANALYZE gone_ev_chargers",
    "ANALYZE changed_ev_stations",
)
#: 잠근 뒤에는 고른 행만 쓴다.
_MERGE = (
    "DELETE FROM ev_charger_status c USING gone_ev_chargers g"
    " WHERE g.station_id = c.station_id AND g.charger_id = c.charger_id",
    "DELETE FROM ev_stations s WHERE NOT EXISTS (SELECT 1 FROM new_ev_stations n WHERE n.station_id = s.station_id)",
    # 더 늦은 상태를 남긴다. 같은 시각에 상태가 다르면 `merge`처럼 어느 쪽도 믿지 않는다.
    """UPDATE ev_charger_status c SET speed = n.speed, updated = greatest(c.updated, n.updated),
              status = CASE WHEN c.updated IS NULL OR n.updated > c.updated THEN n.status
                            WHEN n.updated = c.updated AND n.status IS DISTINCT FROM c.status THEN NULL
                            ELSE c.status END
       FROM changed_ev_chargers n WHERE NOT n.added AND n.station_id = c.station_id AND n.charger_id = c.charger_id
        AND """ + _CHARGER_CHANGED,
    "INSERT INTO ev_charger_status (station_id, charger_id, speed, status, updated)"
    " SELECT station_id, charger_id, speed, status, updated FROM changed_ev_chargers WHERE added",
    "UPDATE ev_stations s SET " + ", ".join(f"{name} = n.{name}" for name in _STATION_COLUMNS)
    + " FROM changed_ev_stations n WHERE NOT n.added AND n.station_id = s.station_id",
    f"INSERT INTO ev_stations (station_id, {', '.join(_STATION_COLUMNS)})"
    f" SELECT station_id, {', '.join(_STATION_COLUMNS)} FROM changed_ev_stations WHERE added",
    _RECOUNT_CHANGED,
)


async def publish_stations(session, items: list[dict], at: datetime, received: datetime | None = None) -> None:
    """전량을 게시하는 transaction에서 지도용 표를 맞춘다. 이미 받은 더 늦은 상태는 남긴다.

    `at`은 전량을 부르기 시작한 때, `received`는 전량과 함께 이어 받은 변경의 끝이다.
    새 자료를 임시 표에 담고 바뀐 행을 고른 뒤에 `ev_status_feed`를 잠근다. 5분 회차는 그 행을 쓰는 동안만 기다린다.
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    for statement in _STAGE:
        await session.execute(text(statement))
    for start in range(0, len(items), 1000):
        await _stage_chunk(session, items[start:start + 1000])
    for statement in _COMPARE:
        await session.execute(text(statement))
    await session.execute(text("SET LOCAL lock_timeout = '90s'"))
    await session.execute(text("INSERT INTO ev_status_feed (id) VALUES (1) ON CONFLICT DO NOTHING"))
    feed = (await session.execute(text(
        "SELECT status_received_at, contiguous_since, last_round_at FROM ev_status_feed WHERE id = 1 FOR UPDATE"))).one()
    held = time.monotonic()
    for statement in _MERGE:
        await session.execute(text(statement))
    until = max(at, received or at)
    # 회차가 이어지기 시작한 때의 앞 9분은 그 첫 회차가 받았다. 전량이 그때까지 이었으면 빈틈이 없다.
    if feed.last_round_at is not None and feed.contiguous_since is not None \
            and feed.contiguous_since - until <= CONTIGUOUS:
        until = max(until, feed.last_round_at)
    if feed.status_received_at is not None:
        until = max(until, feed.status_received_at)
    await session.execute(text(
        "UPDATE ev_status_feed SET revision = revision + 1, status_received_at = :until WHERE id = 1"), {"until": until})
    logger.info("ev_status 전량 합치기 %.1f초", time.monotonic() - held)


async def _stage_chunk(session, items: list[dict]) -> None:
    chargers = [(item["provider_id"], c) for item in items for c in item["chargers"]]
    await session.execute(text(
        """INSERT INTO new_ev_chargers (station_id, charger_id, speed, status, updated)
           SELECT * FROM unnest(CAST(:stations AS text[]), CAST(:chargers AS text[]), CAST(:speeds AS smallint[]),
                                CAST(:statuses AS text[]), CAST(:stamps AS text[]))"""),
        {"stations": [sid for sid, _ in chargers], "chargers": [c["id"] for _, c in chargers],
         "speeds": [speed_level(c.get("kw")) for _, c in chargers],
         "statuses": [c.get("status") or None for _, c in chargers],
         "stamps": [valid_stamp(c.get("updated")) or None for _, c in chargers]})
    rows = []
    for item in items:
        totals = [0, 0, 0, 0]
        for charger in item["chargers"]:
            totals[speed_level(charger.get("kw"))] += 1
        unknown, slow, fast, rapid = totals
        parts = (item.get("name"), item.get("address"), item.get("operator"), item["provider_id"])
        rows.append({
            "station_id": item["provider_id"], "name": item.get("name") or "", "address": item.get("address"),
            "longitude": item.get("longitude"), "latitude": item.get("latitude"), "max_kw": item.get("max_kw"),
            "search_text": "\n".join(part for part in parts if part).lower(),
            "slow_total": slow, "fast_total": fast, "rapid_total": rapid, "unknown_total": unknown,
        })
    columns = {"station_id": "text", **_STATION_COLUMNS}
    arrays = ", ".join(f"CAST(:{name} AS {kind}[])" for name, kind in columns.items())
    await session.execute(text(f"INSERT INTO new_ev_stations ({', '.join(columns)}) SELECT * FROM unnest({arrays})"),
                          {name: [row[name] for row in rows] for name in columns})


async def needs_full(session, *, now: datetime | None = None) -> bool:
    """이어짐이 끊겨 대기 수를 숨기고 있고, 원천은 살아 있으며, 오늘 전량을 받지 않았는가."""
    now = now or now_utc()
    feed = (await session.execute(text(
        "SELECT status_received_at, last_round_at FROM ev_status_feed WHERE id = 1"))).one_or_none()
    if feed is None or feed.status_received_at is None or feed.last_round_at is None:
        return False
    if now - feed.status_received_at <= STALE_AFTER or now - feed.last_round_at > CONTIGUOUS + INTERVAL:
        return False
    at = await session.scalar(text(
        "SELECT collected_at FROM mobility_records WHERE dataset = 'ev' AND ordinal = 0"))
    return at is None or serialize_utc(at).astimezone(SEOUL_TZ).date() < now.astimezone(SEOUL_TZ).date()


async def claim_recovery(factory) -> bool:
    """전량으로 되살릴 때면 오늘의 한 번을 쓰고 참을 준다. 그 수집이 실패해도 내일까지 다시 하지 않는다."""
    today = now_utc().astimezone(SEOUL_TZ).date()
    async with factory.begin() as session:
        return await needs_full(session) and await session.scalar(text(
            "UPDATE ev_status_feed SET recovery_on = :today WHERE id = 1"
            " AND recovery_on IS DISTINCT FROM CAST(:today AS date) RETURNING id"), {"today": today}) is not None


async def recent_runs(session, limit: int = 30) -> list:
    return list((await session.execute(text(
        "SELECT started_at, finished_at, outcome, calls, received, changed, error FROM ev_status_runs"
        " ORDER BY started_at DESC, id DESC LIMIT :limit"), {"limit": limit})).all())


async def loop_state(session, enabled: bool) -> LoopState:
    """공용 수집 목록과 시간표가 읽는 지금 상태."""
    if session.get_bind().dialect.name != "postgresql":
        return LoopState(enabled=False)
    feed = (await session.execute(text(
        "SELECT due_at, last_round_at, failures FROM ev_status_feed WHERE id = 1"))).one_or_none()
    _, calls = await freshness(session)
    waits = feed.due_at - feed.last_round_at if feed and feed.due_at and feed.last_round_at and not feed.failures else None
    return LoopState(
        enabled=enabled, interval=waits if waits and INTERVAL < waits <= MAX_INTERVAL else None,
        next_run_at=feed.due_at if enabled and feed else None, calls_today=calls, calls_limit=DAILY_CALLS,
        runs=[LoopRun(started_at=r.started_at, result=_RESULTS[r.outcome], note=_NOTES.get(r.outcome),
                      seconds=(r.finished_at - r.started_at).total_seconds() if r.finished_at else None)
              for r in await recent_runs(session)])


async def freshness(session) -> tuple[int | None, int]:
    """(상태를 받은 뒤 지난 초, 오늘 부른 수). 아직 받은 적이 없으면 나이는 None이다."""
    if session.get_bind().dialect.name != "postgresql":
        return None, 0
    now = now_utc()
    received = await session.scalar(text("SELECT status_received_at FROM ev_status_feed WHERE id = 1"))
    calls = await session.scalar(text("SELECT calls FROM ev_daily_budget WHERE day = :day"),
                                 {"day": now.astimezone(SEOUL_TZ).date()})
    return None if received is None else max(0, int((now - received).total_seconds())), calls or 0
