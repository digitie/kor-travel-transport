"""충전소 지도와 검색. 전량을 게시할 때 만든 `ev_stations`를 읽는다. 계약은 docs/design/ev-live-status.md에 있다."""

import hashlib
import math
import time
import zlib
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import FiniteFloat
from pydantic_core import from_json, to_json
from sqlalchemy import text

from app.core.conditional import matches_export_etag
from app.core.problems import ProblemCode, unavailable
from app.core.time_utils import serialize_utc
from app.ev_stations import snapshot
from app.schemas import EvMap, EvMapCluster, EvMapCounts, EvMapStation, EvSearch
from app.services.current_projection import active
from app.services.ev_values import SPEEDS, speed_name
from app.services.place_map_admission import place_map_admission
from app.services.transport_valkey import TTL

#: 이보다 많으면 낱개 대신 묶음을 준다. 묶음의 수도 이 안이다(칸을 키워 맞춘다).
MAX_ITEMS = 300
NEAREST = 20
SEARCH_ROWS = 20
#: 범위의 합은 이 단계까지만 Valkey에 둔다. 더 좁은 범위는 색인으로 바로 센다.
SHARED_ZOOM = 12
#: 묶음의 칸은 확대 단계마다 고정된 격자다(화면에서 약 128px). 가로세로 네 칸을 한 타일로 저장한다.
TILE = 4
#: 상태 회차마다 새 키가 되는 대기 합은 다음 회차까지만 둔다.
AVAILABLE_TTL = 300
#: 10분에 새로 쓰는 값의 수. 범위를 바꿔 가며 불러도 저장소를 채우지 못한다.
SHARED_WRITES = 1000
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
    """이 API가 센 타일, 범위의 합, 검색 결과를 Valkey에 두고 다시 읽는다. 꺼지거나 비거나 틀리면 PostgreSQL에서 다시 센다.

    키에 세대나 상태 번호가 들어가므로 바뀐 뒤에는 옛 값을 찾지 않는다. 지우지 않고 저절로 사라지게 둔다.
    """

    def __init__(self) -> None:
        self._until = 0.0
        self._left = 0

    async def read(self, session, *identities: tuple) -> list:
        store = active(session)
        if store is None:
            return [None] * len(identities)
        keys = [store.private_key("ev_map", to_json(identity)) for identity in identities]
        found = await store.read(keys)
        return [_unpack(found.get(key)) for key in keys]

    async def write(self, session, values: dict, ttl: int = TTL) -> None:
        if (store := active(session)) is None:
            return
        now = time.monotonic()
        if now >= self._until:
            self._until, self._left = now + TTL, SHARED_WRITES
        if self._left >= len(values):
            self._left -= len(values)
            await store.write({store.private_key("ev_map", to_json(identity)): zlib.compress(to_json(value), 1)
                               for identity, value in values.items()}, ttl)


def _unpack(body: bytes | None):
    try:
        return None if body is None else from_json(zlib.decompress(body))
    except (ValueError, zlib.error):
        return None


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


async def _counts(session, shared: Shared, version: tuple, where: str, box: dict, zoom: int, speeds: tuple[str, ...]):
    """범위 전체의 합. 상태 번호가 같은 동안만 다시 쓴다."""
    identity = ("counts", *version, tuple(box.values()), speeds)
    (found,) = await shared.read(session, identity) if zoom <= SHARED_ZOOM else (None,)
    if found is None:
        total, available, _ = _columns(speeds)
        found = list((await session.execute(text(
            f"SELECT count(*), coalesce(sum({total}), 0), coalesce(sum({available}), 0) FROM ev_stations WHERE {where}"),
            box)).one())
        if zoom <= SHARED_ZOOM:
            await shared.write(session, {identity: found}, AVAILABLE_TTL)
    return EvMapCounts(stations=found[0], chargers=found[1], available=found[2])


async def _clusters(session, shared: Shared, generation: str, box: dict, zoom: int, speeds: tuple[str, ...]):
    """범위에 걸친 칸의 묶음. 칸 전체를 세므로 지도를 움직여도 위치와 수가 흔들리지 않는다."""
    width, height = box["east"] - box["west"], box["north"] - box["south"]
    size = 360 / 2**zoom / 4
    while (width / size + 2) * (height / (size * 0.8) + 2) > MAX_ITEMS:
        size *= 2
    left, right = (math.floor(box[k] / size) for k in ("west", "east"))
    bottom, top = (math.floor(box[k] / (size * 0.8)) for k in ("south", "north"))
    tiles = {(x, y): ("tile", generation, size, x, y, speeds)
             for x in range(left // TILE, right // TILE + 1) for y in range(bottom // TILE, top // TILE + 1)}
    cells = dict(zip(tiles, await shared.read(session, *tiles.values()), strict=True))
    if missing := [tile for tile, value in cells.items() if value is None]:
        for tile in missing:
            cells[tile] = []
        side = size * TILE
        # 경계의 점이 반올림으로 빠지지 않게 조금 넓혀 읽고, 칸 번호로 다시 고른다.
        area = dict(west=min(x for x, _ in missing) * side - 1e-9, east=(max(x for x, _ in missing) + 1) * side + 1e-9,
                    south=min(y for _, y in missing) * side * 0.8 - 1e-9,
                    north=(max(y for _, y in missing) + 1) * side * 0.8 + 1e-9)
        for x, y, n, lng, lat in await session.execute(text(
                f"""SELECT floor(longitude / CAST(:size AS float8))::int AS x,
                           floor(latitude / (CAST(:size AS float8) * 0.8))::int AS y,
                           count(*), sum((longitude * 1000000)::bigint), sum((latitude * 1000000)::bigint)
                    FROM ev_stations WHERE {INSIDE} AND {_columns(speeds)[2]} GROUP BY 1, 2 ORDER BY 1, 2"""),
                {**area, "size": size}):
            if (tile := (x // TILE, y // TILE)) in missing:
                # 정수로 더해야 행을 읽는 순서가 바뀌어도 끝자리까지 같다.
                cells[tile].append([x, y, round(int(lng) / n) / 1000000, round(int(lat) / n) / 1000000, n])
        await shared.write(session, {tiles[tile]: cells[tile] for tile in missing})
    return [EvMapCluster(longitude=lng, latitude=lat, count=n) for tile in cells.values()
            for x, y, lng, lat, n in tile if left <= x <= right and bottom <= y <= top]


async def read_map(session, shared: Shared, version: tuple, box: dict, zoom: int, speeds: tuple[str, ...],
                   center: tuple[float, float]) -> dict:
    """`version`은 (전량 세대, 상태 번호, 상태를 받은 시각)이다. 가운데 좌표는 이용자의 위치일 수 있어 저장소에 보내지 않는다."""
    total, available, wanted = _columns(speeds)
    where = f"{INSIDE} AND {wanted}"
    fields = f"station_id, name, address, longitude, latitude, max_kw, {total} AS total, {available} AS available"
    counts = await _counts(session, shared, version, where, box, zoom, speeds)
    clusters = []
    items, nearest = [], []
    if counts.stations <= MAX_ITEMS:
        if counts.stations:
            items = (await session.execute(text(
                f"SELECT {fields} FROM ev_stations WHERE {where} ORDER BY station_id"), box)).all()
            nearest = items
    else:
        clusters = await _clusters(session, shared, version[0], box, zoom, speeds)
        # 색인의 거리는 경도를 0.8로 어림한다. 넉넉히 꺼내 실제에 가까운 거리로 다시 고른다.
        nearest = (await session.execute(text(
            f"SELECT {fields} FROM ev_stations WHERE {where}"
            f" ORDER BY {POSITION} <-> point(CAST(:x AS float8) * 0.8, :y) LIMIT {NEAREST * 3}"),
            {**box, "x": center[0], "y": center[1]})).all()
    nearest = sorted(nearest, key=lambda row: _distance(center, row))[:NEAREST]
    return dict(counts=counts, clusters=clusters, items=[_station(r) for r in items],
                nearest=[_station(r) for r in nearest])


async def find_stations(session, shared: Shared, generation: str, term: str, speeds: tuple[str, ...]) -> list:
    """한 곳 더 찾아 더 있는지 알린다. 찾은 번호는 전량을 다시 받을 때까지 그대로라 저장소에 두고, 대기 수는 늘 새로 읽는다."""
    total, available, wanted = _columns(speeds)
    fields = f"station_id, name, address, longitude, latitude, max_kw, {total} AS total, {available} AS available"
    identity = ("search", generation, term, speeds)
    (ids,) = await shared.read(session, identity)
    if ids is not None:
        rows = (await session.execute(text(
            f"SELECT {fields} FROM ev_stations WHERE station_id = ANY(CAST(:ids AS text[]))"), {"ids": ids})).all()
        if len(rows) == len(ids):
            return sorted(rows, key=lambda row: ids.index(row.station_id))
    # 이름이 `search_text`의 맨 앞이다.
    rows = (await session.execute(text(
        f"""SELECT {fields} FROM ev_stations WHERE strpos(search_text, CAST(:term AS text)) > 0 AND {wanted}
            ORDER BY NOT starts_with(search_text, CAST(:term AS text)), name, station_id LIMIT {SEARCH_ROWS + 1}"""),
        {"term": term})).all()
    await shared.write(session, {identity: [row.station_id for row in rows]})
    return rows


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
        version = (head.generation, revision, received)
        etag = _etag("map", version, key)
        if matches_export_etag(request.headers.get("if-none-match"), etag):
            return _respond(request, etag, None)
        if box["west"] > box["east"] or box["south"] > box["north"]:
            found = dict(counts=EvMapCounts(stations=0, chargers=0, available=0), clusters=[], items=[], nearest=[])
        else:
            found = await read_map(session, shared, version, box, zoom, speeds, center)
        body = EvMap(status_received_at=received, **head.model_dump(), **found)
        return _respond(request, etag, body.model_dump_json().encode())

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
        rows = await find_stations(session, shared, head.generation, term, speeds)
        body = EvSearch(status_received_at=received, **head.model_dump(),
                        items=[_station(r) for r in rows[:SEARCH_ROWS]], truncated=len(rows) > SEARCH_ROWS)
        return _respond(request, etag, body.model_dump_json().encode())

    return router
