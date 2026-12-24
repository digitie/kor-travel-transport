"""충전소 지도와 검색. 전량을 게시할 때 만든 `ev_stations`를 읽는다. 계약은 docs/design/ev-live-status.md에 있다."""

import hashlib
import math
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import FiniteFloat
from sqlalchemy import text

from app.core.conditional import matches_export_etag
from app.core.problems import ProblemCode, unavailable
from app.core.time_utils import serialize_utc
from app.ev_stations import snapshot
from app.schemas import EvMap, EvMapCluster, EvMapCounts, EvMapStation, EvSearch
from app.services.ev_values import SPEEDS, speed_name
from app.services.place_map_admission import place_map_admission

#: 이보다 많으면 낱개 대신 묶음을 준다. 묶음의 수도 이 안이다.
MAX_ITEMS = 300
NEAREST = 20
SEARCH_ROWS = 20
#: 이 단계까지는 어디를 보든 전국 묶음이라 상태가 바뀔 때까지 한 번 만든 답을 다시 쓴다.
SHARED_ZOOM = 7
SHARED_ENTRIES = 16
CACHE_CONTROL = "public, max-age=60"
#: 한국의 경도와 위도. 수집이 받는 좌표의 범위와 같다.
WEST, SOUTH, EAST, NORTH = 124.0, 32.0, 132.0, 40.0
#: 색인과 같은 식이라야 색인을 쓴다.
POSITION = "point(longitude * 0.8, latitude)"
INSIDE = f"{POSITION} <@ box(point(CAST(:west AS float8) * 0.8, :south), point(CAST(:east AS float8) * 0.8, :north))"

#: 게이트웨이가 같은 키를 두 번 받지 않아 쉼표로 잇는다.
Speeds = Annotated[str | None, Query(pattern=r"^(slow|fast|rapid)(,(slow|fast|rapid)){0,2}$",
                                     description="고를 속도. 쉼표로 잇는다. 생략하면 모두")]


class Shared:
    """전국 묶음의 답. 상태 번호가 바뀌면 모두 버린다."""

    def __init__(self) -> None:
        self.version: tuple | None = None
        self.bodies: dict[str, bytes] = {}

    def get(self, version: tuple, key: str) -> bytes | None:
        return self.bodies.get(key) if self.version == version else None

    def put(self, version: tuple, key: str, body: bytes) -> None:
        if self.version != version:
            self.version, self.bodies = version, {}
        if len(self.bodies) < SHARED_ENTRIES:
            self.bodies[key] = body


async def feed_state(session) -> tuple[int, datetime | None]:
    """(상태 번호, 상태를 받은 시각)"""
    if session.get_bind().dialect.name != "postgresql":
        return 0, None
    row = (await session.execute(text(
        "SELECT revision, status_received_at FROM ev_status_feed WHERE id = 1"))).one_or_none()
    return (0, None) if row is None else (row[0], row[1] and serialize_utc(row[1]))


async def _head(session):
    if session.get_bind().dialect.name != "postgresql":
        raise unavailable(ProblemCode.EXPORT_NO_HISTORY, "아직 수집된 충전소 자료가 없습니다.")
    head = await snapshot(session, None)
    revision, received = await feed_state(session)
    # 원장은 있어도 지도용 표는 이 기능을 켠 뒤 첫 전량 수집이 채운다.
    if not await session.scalar(text("SELECT EXISTS (SELECT 1 FROM ev_stations)")):
        raise unavailable(ProblemCode.EXPORT_NO_HISTORY, "아직 지도에 보일 충전소 자료가 없습니다.")
    return head, revision, received


def _speeds(value: str | None) -> tuple[str, ...]:
    chosen = (value or "").split(",")
    return tuple(name for name in SPEEDS if name in chosen)


def _columns(speeds: tuple[str, ...]) -> tuple[str, str, str]:
    """(충전기 수, 대기 수, 조건). 이름은 `SPEEDS`에서만 와서 SQL에 그대로 넣는다."""
    names = speeds or SPEEDS
    total = "(" + " + ".join(f"{name}_total" for name in names) + ")"
    available = "(" + " + ".join(f"{name}_available" for name in names) + ")"
    return total, available, f"{total} > 0" if speeds else "TRUE"


def _station(row) -> EvMapStation:
    return EvMapStation(
        station_id=row.station_id, name=row.name, address=row.address, longitude=row.longitude, latitude=row.latitude,
        speed=speed_name(row.max_kw), max_kw=row.max_kw, available=row.available, total=row.total)


def _distance(center: tuple[float, float], row) -> tuple[float, str]:
    east = (row.longitude - center[0]) * math.cos(math.radians(center[1]))
    return east * east + (row.latitude - center[1]) ** 2, row.station_id


async def _clusters(session, where: str, box: dict, total: str, available: str, zoom: int):
    """범위를 칸으로 나눠 센다. 칸이 많으면 두 배씩 키워 합친다."""
    size = max(360 / 2**zoom / 4, (box["east"] - box["west"]) / 16, (box["north"] - box["south"]) / 12.8)
    rows = (await session.execute(text(
        f"""SELECT floor(longitude / CAST(:size AS float8))::int AS x,
                   floor(latitude / (CAST(:size AS float8) * 0.8))::int AS y, count(*) AS count,
                   sum(longitude) AS longitude, sum(latitude) AS latitude,
                   sum({total}) AS total, sum({available}) AS available
            FROM ev_stations WHERE {where} GROUP BY 1, 2"""), {**box, "size": size})).all()
    counts = EvMapCounts(stations=sum(r.count for r in rows), chargers=sum(r.total for r in rows),
                         available=sum(r.available for r in rows))
    cells = {(r.x, r.y): (r.count, r.longitude, r.latitude) for r in rows}
    while len(cells) > MAX_ITEMS:
        merged: dict[tuple[int, int], tuple] = {}
        for (x, y), cell in cells.items():
            old = merged.get((x // 2, y // 2), (0, 0.0, 0.0))
            merged[x // 2, y // 2] = tuple(a + b for a, b in zip(old, cell, strict=True))
        cells = merged
    return counts, [EvMapCluster(longitude=round(lng / n, 6), latitude=round(lat / n, 6), count=n)
                    for _, (n, lng, lat) in sorted(cells.items())]


async def read_map(session, box: dict, zoom: int, speeds: tuple[str, ...], center: tuple[float, float]) -> dict:
    total, available, wanted = _columns(speeds)
    where = f"{INSIDE} AND {wanted}"
    fields = f"station_id, name, address, longitude, latitude, max_kw, {total} AS total, {available} AS available"
    counts, clusters = await _clusters(session, where, box, total, available, zoom)
    items, nearest = [], []
    if counts.stations <= MAX_ITEMS:
        clusters = []
        if counts.stations:
            items = (await session.execute(text(
                f"SELECT {fields} FROM ev_stations WHERE {where} ORDER BY station_id"), box)).all()
            nearest = items
    else:
        # 색인의 거리는 경도를 0.8로 어림한다. 넉넉히 꺼내 실제에 가까운 거리로 다시 고른다.
        nearest = (await session.execute(text(
            f"SELECT {fields} FROM ev_stations WHERE {where}"
            f" ORDER BY {POSITION} <-> point(CAST(:x AS float8) * 0.8, :y) LIMIT {NEAREST * 3}"),
            {**box, "x": center[0], "y": center[1]})).all()
    nearest = sorted(nearest, key=lambda row: _distance(center, row))[:NEAREST]
    return dict(counts=counts, clusters=clusters, items=[_station(r) for r in items],
                nearest=[_station(r) for r in nearest])


def _etag(*parts) -> str:
    return '"' + hashlib.sha256(repr(parts).encode()).hexdigest()[:32] + '"'


def _respond(request: Request, etag: str, body: bytes | None) -> Response:
    headers = {"ETag": etag, "Cache-Control": CACHE_CONTROL}
    if body is None:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


def ev_map_router(get_db):
    router = APIRouter(prefix="/ev")
    shared = Shared()
    not_modified = {304: {"description": "If-None-Match와 같은 자료"}}

    @router.get("/map", response_model=EvMap, responses=not_modified)
    @place_map_admission
    async def ev_map(
        request: Request,
        min_longitude: Annotated[FiniteFloat, Query(ge=-180, le=180)],
        min_latitude: Annotated[FiniteFloat, Query(ge=-90, le=90)],
        max_longitude: Annotated[FiniteFloat, Query(ge=-180, le=180)],
        max_latitude: Annotated[FiniteFloat, Query(ge=-90, le=90)],
        zoom: Annotated[int, Query(ge=4, le=20)],
        speed: Speeds = None,
        center_longitude: Annotated[FiniteFloat | None, Query(ge=-180, le=180)] = None,
        center_latitude: Annotated[FiniteFloat | None, Query(ge=-90, le=90)] = None,
        session=Depends(get_db),
    ):
        """범위 안의 충전소. 300곳까지는 낱개로, 넘으면 묶음으로 준다. 수는 늘 범위 전체의 합이다."""
        if min_longitude > max_longitude or min_latitude > max_latitude:
            raise HTTPException(422, "지도 범위의 네 경계와 순서를 확인하세요.")
        if (center_longitude is None) != (center_latitude is None):
            raise HTTPException(422, "가운데의 경도와 위도를 함께 지정하세요.")
        box = dict(west=max(WEST, min_longitude), south=max(SOUTH, min_latitude),
                   east=min(EAST, max_longitude), north=min(NORTH, max_latitude))
        if center_longitude is None:
            center = ((min_longitude + max_longitude) / 2, (min_latitude + max_latitude) / 2)
        else:
            center = (center_longitude, center_latitude)
        speeds = _speeds(speed)
        head, revision, received = await _head(session)
        key = repr((tuple(box.values()), zoom, speeds, center))
        version = (head.generation, revision)
        etag = _etag("map", version, key)
        if matches_export_etag(request.headers.get("if-none-match"), etag):
            return _respond(request, etag, None)
        if zoom > SHARED_ZOOM or (body := shared.get(version, key)) is None:
            if box["west"] > box["east"] or box["south"] > box["north"]:
                found = dict(counts=EvMapCounts(stations=0, chargers=0, available=0), clusters=[], items=[], nearest=[])
            else:
                found = await read_map(session, box, zoom, speeds, center)
            body = EvMap(status_received_at=received, **head.model_dump(), **found).model_dump_json().encode()
            if zoom <= SHARED_ZOOM:
                shared.put(version, key, body)
        return _respond(request, etag, body)

    @router.get("/search", response_model=EvSearch, responses=not_modified)
    @place_map_admission
    async def ev_search(
        request: Request,
        q: Annotated[str, Query(max_length=100)],
        speed: Speeds = None,
        session=Depends(get_db),
    ):
        """이름, 주소, 운영사, 충전소 ID에 그 글자가 들어 있는 곳. 이름이 그 글자로 시작하는 곳이 앞에 온다."""
        term = q.strip().lower()
        if len(term) < 2 or not term.isprintable():
            raise HTTPException(422, "검색어를 두 글자 이상 적어 주세요.")
        speeds = _speeds(speed)
        head, revision, received = await _head(session)
        etag = _etag("search", head.generation, revision, term, speeds)
        if matches_export_etag(request.headers.get("if-none-match"), etag):
            return _respond(request, etag, None)
        total, available, wanted = _columns(speeds)
        # 이름이 `search_text`의 맨 앞이다.
        rows = (await session.execute(text(
            f"""SELECT station_id, name, address, longitude, latitude, max_kw, {total} AS total, {available} AS available
                FROM ev_stations WHERE strpos(search_text, CAST(:term AS text)) > 0 AND {wanted}
                ORDER BY NOT starts_with(search_text, CAST(:term AS text)), name, station_id LIMIT {SEARCH_ROWS + 1}"""),
            {"term": term})).all()
        body = EvSearch(status_received_at=received, **head.model_dump(),
                        items=[_station(r) for r in rows[:SEARCH_ROWS]], truncated=len(rows) > SEARCH_ROWS)
        return _respond(request, etag, body.model_dump_json().encode())

    return router
