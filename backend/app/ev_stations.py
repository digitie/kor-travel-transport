"""환경공단 충전소의 게시본 조회. 공개·관리·서비스가 같은 필드만 읽는다."""

import hashlib
import re
from types import SimpleNamespace
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import ValidationError
from sqlalchemy import Text, any_, cast, func, or_, select, text
from sqlalchemy.dialects.postgresql import ARRAY

from app.core.problems import ProblemCode, unavailable
from app.core.time_utils import serialize_utc
from app.core.viewport import Bounds, map_bounds
from app.models import MobilityRecord as Record
from app.schemas import (
    EvCharger,
    EvGeneration,
    EvLiveCharger,
    EvLiveStation,
    EvStation,
    EvStationDetail,
    EvStationPage,
)
from app.services.current_projection import active, fingerprint, resolve
from app.services.ev_values import KIND_NAMES, STATION_ID, STATUS_NAMES, speed_name, summary, valid_stamp
from app.services.place_map_admission import place_map_admission

EV = Record.dataset == "ev"
#: 색인과 같은 식이라야 색인을 쓴다.
POSITION = "point(longitude * 0.8, latitude)"
INSIDE = f"{POSITION} <@ box(point(CAST(:west AS float8) * 0.8, :south), point(CAST(:east AS float8) * 0.8, :north))"
#: 이보다 많이 맞으면 후보를 좁히지 않고 원장을 그대로 읽는다. 관리 화면은 범위를 쓰지 않고, 흔한 검색어는 원장을 앞에서부터 읽어도 한 쪽이 금방 찬다.
NARROW = 5000


def inconsistent():
    return unavailable(ProblemCode.EXPORT_SOURCE_INCONSISTENT, "충전소 게시 자료를 확인할 수 없습니다.")


def station(key, payload):
    """원장 전체나 충전기 원문은 전달하지 않는다. 집계도 공개한 충전기에서 다시 계산한다."""
    try:
        if not re.fullmatch(STATION_ID, key) or payload["provider_id"] != key:
            raise inconsistent()
        chargers = []
        seen = set()
        for c in payload["chargers"]:
            cid = c["id"]
            if not re.fullmatch(STATION_ID, cid) or cid in seen:
                raise inconsistent()
            seen.add(cid)
            stamp = valid_stamp(c.get("updated"))
            status = c.get("status") if stamp else None
            chargers.append(EvCharger(
                id=cid, kind=c.get("kind") or None, kw=c.get("kw"),
                status=status or None, updated=stamp or None,
            ).model_dump())
        if not chargers:
            raise inconsistent()
        return EvStation(**summary(dict(
            station_id=key, provider_id=key, name=payload["name"],
            address=payload.get("address"), operator=payload.get("operator"), hours=payload.get("hours"),
            latitude=payload.get("latitude"), longitude=payload.get("longitude"), chargers=chargers,
        )))
    except (AttributeError, KeyError, TypeError, ValidationError):
        raise inconsistent() from None


async def station_rows(session, query, head):
    """같은 스냅샷에서 고른 충전기만 복원한다. 좌표·주소·검색어는 저장소에 보내지 않는다."""
    store = active(session)
    if not store:
        return (await session.execute(query)).all()
    fields = ("provider_id", "name", "address", "operator", "hours", "latitude", "longitude")
    slim = query.with_only_columns(
        Record.ordinal, Record.match_key, fingerprint(session, Record.payload).label("version"),
        *(Record.payload[field].label(field) for field in fields),
    )
    rows = (await session.execute(slim)).mappings().all()

    async def load(missing):
        fresh, safe = {}, {}
        for ordinal, key, payload in await session.execute(select(
            Record.ordinal, Record.match_key, Record.payload,
        ).where(EV, Record.ordinal.in_(missing))):
            try:
                # 추가 원문 필드는 버리고 검증된 공개 충전기만 압축된 배열로 저장한다.
                item = station(key, payload)
            except HTTPException:
                # 다음 페이지 확인용 한 행은 원래처럼 렌더링할 때만 오류가 된다.
                fresh[ordinal] = None
                continue
            safe[ordinal] = fresh[ordinal] = [
                [c.id, c.kind, c.kw, c.status, c.updated] for c in item.chargers
            ]
        return fresh, safe

    values = await resolve(store, "ev_stations", (
        (r["ordinal"], [head.generation, r["match_key"], r["version"]]) for r in rows
    ), load)
    result = []
    for row in rows:
        chargers = values.get(row["ordinal"])
        if chargers is None:
            return (await session.execute(query)).all()
        payload = {k: row[k] for k in fields}
        payload["chargers"] = [
            dict(id=cid, kind=kind, kw=kw, status=status, updated=updated)
            for cid, kind, kw, status, updated in chargers
        ]
        result.append(SimpleNamespace(ordinal=row["ordinal"], match_key=row["match_key"], payload=payload))
    return result


async def full_time(session, payload, at):
    """구형 증분은 0번 시각만 바꿨다. 나머지 행이 증명하는 전량 시각만 복원한다."""
    if "full_collected_at" in payload:
        try:
            value = datetime.fromisoformat(payload["full_collected_at"])
        except (TypeError, ValueError):
            return None
        if value.tzinfo is None:
            return None
    else:
        value, last = (await session.execute(
            select(func.min(Record.collected_at), func.max(Record.collected_at)).where(EV, Record.ordinal > 0)
        )).one()
        if value is None or value != last:
            return None
    value = serialize_utc(value)
    return value if value <= serialize_utc(at) else None


async def require_unique(session, keys):
    # 페이지 밖에 있는 중복도 기존 (dataset, match_key) 인덱스로 확인한다.
    if not keys:
        return
    duplicate = select(Record.match_key).where(EV, Record.match_key.in_(keys)).group_by(
        Record.match_key
    ).having(func.count() > 1).limit(1)
    if await session.scalar(duplicate) is not None:
        raise inconsistent()


async def current(session):
    at = await session.scalar(select(Record.collected_at).where(EV, Record.ordinal == 0))
    if at is None:
        if await session.scalar(select(Record.ordinal).where(EV).limit(1)) is not None:
            raise inconsistent()
        raise unavailable(ProblemCode.EXPORT_NO_HISTORY, "아직 수집된 충전소 자료가 없습니다.")
    at = serialize_utc(at)
    return EvGeneration(collected_at=at, generation=hashlib.sha256(at.isoformat().encode()).hexdigest())


async def snapshot(session, expected):
    if session.bind.dialect.name == "postgresql":
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
    head = await current(session)
    if expected is not None and expected != head.generation:
        raise HTTPException(409, "충전소 자료가 갱신되었습니다. 첫 페이지부터 다시 조회하세요.")
    return head


async def narrow(session, query, box, term):
    """지도용 표의 색인으로 후보를 먼저 고른다. 원장의 JSON을 모두 풀어 보지 않게 할 뿐이고, 결과는 `query`의 조건이 정한다."""
    if session.bind.dialect.name != "postgresql" or not (box or term):
        return query
    wanted, values = [], {}
    if box:
        wanted.append(INSIDE)
        values.update(zip(("west", "south", "east", "north"), box, strict=True))
    if term:
        # 표의 검색 글은 소문자다. 대소문자를 가리는 원장의 조건보다 넓게 고른다.
        wanted.append("strpos(search_text, CAST(:term AS text)) > 0")
        values["term"] = term.lower()
    ids = (await session.scalars(text(
        f"SELECT station_id FROM ev_stations WHERE {' AND '.join(wanted)} LIMIT {NARROW + 1}"), values)).all()
    if len(ids) > NARROW:
        return query
    # 이 표를 채우기 전에 받은 원장만 있을 수 있다.
    if not ids and not await session.scalar(text("SELECT EXISTS (SELECT 1 FROM ev_stations)")):
        return query
    # `in_`은 후보 수마다 다른 문장이 되어 연결에 준비된 문장이 쌓인다. 배열 하나로 넘긴다.
    return query.where(Record.match_key == any_(cast(ids, ARRAY(Text))))


def search(query, term, *, include_hours=False):
    if "\x00" in term:
        raise HTTPException(422, "검색어를 확인하세요.")
    # 비공개 원장 열이 검색 일치 여부로 노출되지 않게 한다.
    fields = [Record.match_key, *(Record.payload[k].as_string() for k in ("name", "address", "operator"))]
    if include_hours:
        fields.append(Record.payload["hours"].as_string())
    return query.where(or_(*(value.contains(term, autoescape=True) for value in fields)))


async def live(session, items):
    """전량 게시본에 그 뒤 받은 상태를 얹는다. (상태를 받은 시각, 충전소 목록)을 준다. 내보내기는 게시본 그대로다."""
    received, latest = None, {}
    if items and session.bind.dialect.name == "postgresql":
        received = await session.scalar(text("SELECT status_received_at FROM ev_status_feed WHERE id = 1"))
        latest = {(r.station_id, r.charger_id): r for r in await session.execute(text(
            "SELECT station_id, charger_id, status, updated FROM ev_charger_status"
            " WHERE station_id = ANY(CAST(:ids AS text[]))"), {"ids": [item.station_id for item in items]})}
    result = []
    for item in items:
        chargers = []
        for charger in item.chargers:
            row = latest.get((item.station_id, charger.id))
            values = charger.model_dump()
            if row is not None and row.updated:
                values.update(status=row.status, updated=row.updated)
            chargers.append(EvLiveCharger(
                **values, speed=speed_name(charger.kw), kind_name=KIND_NAMES.get(charger.kind),
                status_name=STATUS_NAMES.get(values["status"])).model_dump())
        result.append(EvLiveStation(**summary({**item.model_dump(), "chargers": chargers})))
    return received and serialize_utc(received), result


def ev_router(get_db):
    router = APIRouter(prefix="/ev/stations")
    generation_query = Query(None, pattern=r"^[0-9a-f]{64}$")

    @router.get("", response_model=EvStationPage)
    @place_map_admission
    async def ev_stations(
        request: Request,
        q: str = Query("", max_length=100),
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0, le=10000000),
        generation: str | None = generation_query,
        bounds: Bounds | None = Depends(map_bounds),
        session=Depends(get_db),
    ):
        """이름·주소·운영사·충전소 ID 검색. 지도 범위는 네 경계를 모두 지정한다."""
        query = select(Record.match_key, Record.payload).where(EV)
        box = None
        if bounds:
            min_longitude, min_latitude, max_longitude, max_latitude = bounds
            if min_longitude > max_longitude or min_latitude > max_latitude:
                raise HTTPException(422, "지도 범위의 네 경계와 순서를 확인하세요.")
            box = max(124.0, min_longitude), max(32.0, min_latitude), min(132.0, max_longitude), min(40.0, max_latitude)
            query = query.where(
                Record.payload["longitude"].as_float().between(box[0], box[2]),
                Record.payload["latitude"].as_float().between(box[1], box[3]),
            )
        if term := q.strip():
            query = search(query, term)
        head = await snapshot(session, generation)
        query = await narrow(session, query, box, term)
        rows = await station_rows(session, query.order_by(Record.ordinal).offset(offset).limit(limit + 1), head)
        await require_unique(session, [r.match_key for r in rows[:limit]])
        received, items = await live(session, [station(r.match_key, r.payload) for r in rows[:limit]])
        return EvStationPage(**head.model_dump(), status_received_at=received, items=items, has_more=len(rows) > limit)

    @router.get("/{station_id}", response_model=EvStationDetail)
    async def ev_station(
        station_id: str = Path(pattern=STATION_ID),
        generation: str | None = generation_query,
        session=Depends(get_db),
    ):
        """선택한 세대의 충전소와 소속 충전기를 함께 조회한다."""
        head = await snapshot(session, generation)
        rows = await station_rows(session, select(Record.match_key, Record.payload).where(
            EV, Record.match_key == station_id,
        ).limit(2), head)
        if not rows:
            raise HTTPException(404, "충전소가 없습니다.")
        if len(rows) != 1:
            raise inconsistent()
        received, (item,) = await live(session, [station(station_id, rows[0].payload)])
        return EvStationDetail(**head.model_dump(), status_received_at=received, item=item)

    return router
