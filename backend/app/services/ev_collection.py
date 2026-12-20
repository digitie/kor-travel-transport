"""환경공단 충전기 원장과 최근 10분 상태 반영."""

from datetime import datetime
from xml.etree import ElementTree

import httpx
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.time_utils import SEOUL_TZ, now_utc
from app.mobility import lock_generation
from app.models import EvDailyBudget, MobilityRecord
from app.services.mobility_collection import coordinate, number


async def reserve(factory):
    day = now_utc().astimezone(SEOUL_TZ).date()
    async with factory.begin() as session:
        insert = pg_insert if session.bind.dialect.name == "postgresql" else sqlite_insert
        stmt = (
            insert(EvDailyBudget)
            .values(day=day, calls=1)
            .on_conflict_do_update(
                index_elements=["day"],
                set_={"calls": EvDailyBudget.calls + 1},
                where=EvDailyBudget.calls < 900,
            )
        )
        if await session.scalar(stmt.returning(EvDailyBudget.calls)) is None:
            raise RuntimeError("전기차 일일 수집 예산 소진")


async def fetch(factory, client, key, incremental):
    endpoint = "getChargerStatus" if incremental else "getChargerInfo"
    params = {"serviceKey": key, "numOfRows": 9999}
    if incremental:
        params["period"] = 10
    count = 0
    for page in range(1, 901):
        await reserve(factory)
        response = await client.get(
            f"https://apis.data.go.kr/B552584/EvCharger/{endpoint}", params={**params, "pageNo": page}
        )
        response.raise_for_status()
        root = ElementTree.fromstring(response.content)
        if root.findtext(".//resultCode") != "00" or int(root.findtext(".//pageNo")) != page:
            raise ValueError("충전기 응답 오류")
        total = int(root.findtext(".//totalCount"))
        items = root.findall(".//item")
        for item in items:
            yield {c.tag: (c.text or "").strip() for c in item}
        count += len(items)
        if count == total:
            return
        if not items or count > total:
            break
    raise ValueError("충전기 응답 누락")


def summary(station):
    chargers = station["chargers"]
    station.update(
        total=len(chargers),
        available=sum(c["status"] == "2" for c in chargers),
        max_kw=max((c["kw"] for c in chargers if c["kw"] is not None), default=None),
    )
    return station


def valid_stamp(value):
    if value and len(value) == 14 and value.isascii() and value.isdigit():
        try:
            datetime.strptime(value, "%Y%m%d%H%M%S")
            return value
        except ValueError:
            pass
    return ""


def merge_status(charger, stamp, status):
    previous = valid_stamp(charger.get("updated"))
    if not stamp or stamp < previous:
        return False
    if stamp == previous:
        if charger["status"] == status or charger["status"] is None:
            return False
        # 같은 시각에 상태가 충돌하면 다음 관측까지 대기 대수에서 제외한다.
        status = None
    charger.update(updated=stamp, status=status)
    return True


async def stations(factory, key, incremental, at):
    indexed = {}
    async with httpx.AsyncClient(timeout=60) as client:
        async for row in fetch(factory, client, key, incremental):
            sid, cid = row["statId"], row["chgerId"]
            if not sid or not cid:
                raise ValueError("충전기 식별자 누락")
            if incremental:
                stamp = valid_stamp(row.get("statUpdDt"))
                if stamp:
                    merge_status(indexed.setdefault(sid, {}).setdefault(cid, {}), stamp, row["stat"])
                continue
            if row.get("delYn") == "Y":
                continue
            station = indexed.setdefault(
                sid,
                dict(
                    provider_id=sid,
                    name=row["statNm"],
                    address=row.get("addr"),
                    latitude=coordinate(row.get("lat"), 32, 40),
                    longitude=coordinate(row.get("lng"), 124, 132),
                    operator=row.get("busiNm"),
                    hours=row.get("useTime"),
                    chargers={},
                ),
            )
            charger = station["chargers"].setdefault(
                cid,
                dict(id=cid, kind=row.get("chgerType"), kw=number(row.get("output")), status=None, updated=None),
            )
            stamp = valid_stamp(row.get("statUpdDt"))
            if merge_status(charger, stamp, row.get("stat")) and charger["status"] is not None:
                charger.update(kind=row.get("chgerType"), kw=number(row.get("output")))
    if incremental:
        return await apply_delta(factory, indexed, at)
    for station in indexed.values():
        station["chargers"] = list(station["chargers"].values())
    return [summary(s) for s in indexed.values()]


async def apply_delta(factory, indexed, at):
    changed = 0
    async with factory.begin() as session:
        condition = MobilityRecord.dataset == "ev"
        if await lock_generation(session, "ev", at) is None:
            raise ValueError("충전기 원장 필요")
        keys = list(indexed)
        for start in range(0, len(keys), 500):
            stmt = select(MobilityRecord).where(
                condition, MobilityRecord.match_key.in_(keys[start : start + 500])
            )
            for record in await session.scalars(stmt.with_for_update()):
                station = record.payload.copy()
                chargers = [dict(c) for c in station["chargers"]]
                for charger in chargers:
                    row = indexed[record.match_key].get(charger["id"])
                    if row and merge_status(charger, row["updated"], row["status"]):
                        changed += 1
                station["chargers"] = chargers
                record.payload = summary(station)
        await session.execute(
            update(MobilityRecord).where(condition, MobilityRecord.ordinal == 0).values(collected_at=at)
        )
    return changed
