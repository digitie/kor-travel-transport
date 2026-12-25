"""환경공단 충전기 전량 수집. 상태만 짧게 받는 회차는 `ev_status`에 있다."""

import logging
import re
from contextlib import suppress
from xml.etree import ElementTree

import httpx
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.time_utils import SEOUL_TZ, now_utc
from app.models import EvDailyBudget
from app.services.ev_status import fetch_pages, merge
from app.services.ev_values import CHARGER_KIND, CHARGER_STATUS, STATION_ID, summary, valid_stamp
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


async def fetch(factory, client, key):
    params = {"serviceKey": key, "numOfRows": 9999}
    count = 0
    expected = None
    seen = set()
    for page in range(1, 901):
        await reserve(factory)
        response = await client.get(
            "https://apis.data.go.kr/B552584/EvCharger/getChargerInfo", params={**params, "pageNo": page}
        )
        response.raise_for_status()
        root = ElementTree.fromstring(response.content)
        if root.findtext(".//resultCode") != "00" or int(root.findtext(".//pageNo")) != page:
            raise ValueError("충전기 응답 오류")
        total = int(root.findtext(".//totalCount"))
        if expected is not None and total != expected:
            raise ValueError("충전기 응답 총건수 변경")
        expected = total
        items = root.findall(".//item")
        for item in items:
            row = {c.tag: (c.text or "").strip() for c in item}
            pair = row.get("statId"), row.get("chgerId")
            if pair in seen:
                raise ValueError("전량 응답 충전기 중복")
            seen.add(pair)
            yield row
        count += len(items)
        if count == total:
            return
        if not items or count > total:
            break
    raise ValueError("충전기 응답 누락")


def merge_status(charger, stamp, status):
    if status and not re.fullmatch(CHARGER_STATUS, status):
        raise ValueError("충전기 상태 코드 오류")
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


async def latest_status(factory, client, key):
    """전량을 받는 7분 동안 바뀐 상태. (부르기 시작한 때, 충전기마다 마지막 상태)를 준다. 못 받으면 전량만 쓴다."""
    begun, found = now_utc(), {}
    try:
        async for changes in fetch_pages(client, key, lambda: reserve(factory)):
            for pair, (stamp, status) in changes.items():
                merge(found, pair, stamp, status)
    except Exception as error:  # noqa: BLE001 - 주소에 키가 있어 종류만 남긴다.
        logging.getLogger(__name__).warning("전량 뒤의 상태를 받지 못함 %s", type(error).__name__)
        return None, {}
    return begun, found


async def stations(factory, key, at):
    """(충전소 목록, 마지막 상태를 받기 시작한 때)"""
    indexed = {}
    async with httpx.AsyncClient(timeout=60) as client:
        async for row in fetch(factory, client, key):
            sid, cid = row["statId"], row["chgerId"]
            if row.get("delYn") == "Y":
                continue
            if not re.fullmatch(STATION_ID, sid) or not re.fullmatch(STATION_ID, cid):
                raise ValueError("충전기 식별자 오류")
            if row.get("chgerType") and not re.fullmatch(CHARGER_KIND, row["chgerType"]):
                raise ValueError("충전기 종류 코드 오류")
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
            merge_status(charger, valid_stamp(row.get("statUpdDt")), row.get("stat"))
        tail, changes = await latest_status(factory, client, key)
    for (sid, cid), (stamp, status) in changes.items():
        with suppress(KeyError):
            merge_status(indexed[sid]["chargers"][cid], stamp, status)
    for station in indexed.values():
        station["chargers"] = list(station["chargers"].values())
    items = [summary(s) for s in indexed.values()]
    if items:
        items[0].update(full_collected_at=at.isoformat(), full_count=len(items))
    return items, tail
