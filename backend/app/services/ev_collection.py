"""환경공단 충전기 전량 수집. 상태만 짧게 받는 회차는 `ev_status`에 있다."""

import asyncio
import logging
import re
from contextlib import suppress
from datetime import datetime, timedelta
from xml.etree import ElementTree

import httpx
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.time_utils import SEOUL_TZ, now_utc
from app.models import EvDailyBudget
from app.services.ev_status import CONTIGUOUS, RETRY, ROUND_SECONDS, BudgetSpent, fetch_pages, merge, reserve_call
from app.services.ev_values import CHARGER_KIND, CHARGER_STATUS, STATION_ID, summary, valid_stamp
from app.services.mobility_collection import coordinate, number

#: 전량을 받는 동안 이만큼 지나면 최근 변경을 받는다. 한 쪽이 늦어도 9분 안에 다시 부르게 2분을 남긴다.
FOLLOW_EVERY = timedelta(minutes=7)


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


async def fetch(factory, client, key, after_page):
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
        await after_page()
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


class RecentChanges:
    """전량을 받는 동안 바뀐 상태를 이어 받는다. 전량이 9분을 넘겨도 `received`까지의 변경이 빠지지 않는다.

    호출은 상태 조회의 하루 몫(840회)에서 쓴다. 몫을 다 쓰면 여기만 멈추고, 남겨 둔 60회로 전량을 마친다.
    """

    def __init__(self, factory, client, key, at: datetime) -> None:
        self._factory, self._client, self._key = factory, client, key
        #: 이 시각까지의 변경을 모두 받았다. 전량의 첫 쪽보다 앞선 변경은 전량에 들어 있다.
        self.received = at
        self.found: dict = {}
        self._retry_at = at
        self._stopped = False

    async def follow(self) -> None:
        """쪽 사이에서 부른다. 때가 됐을 때만 받는다."""
        if (now := now_utc()) - self.received >= FOLLOW_EVERY and now >= self._retry_at:
            await self._receive()

    async def finish(self) -> None:
        """전량을 다 받은 뒤 마지막으로 받는다. 여기서 놓치면 이어질 틈이 거의 없어 한 번 더 부른다."""
        if not await self._receive():
            await self._receive()

    async def _receive(self) -> bool:
        begun = now_utc()
        if self._stopped:
            return False
        if begun - self.received > CONTIGUOUS:
            self._stop("9분을 넘겨 끊김")
            return False
        try:
            async with asyncio.timeout(ROUND_SECONDS):
                async for changes in fetch_pages(self._client, self._key, lambda: reserve_call(self._factory)):
                    for pair, (stamp, status) in changes.items():
                        merge(self.found, pair, stamp, status)
        except BudgetSpent:
            self._stop("하루 호출 몫을 다 씀")
            return False
        except Exception as error:  # noqa: BLE001 - 주소에 키가 있어 종류만 남긴다.
            logging.getLogger(__name__).warning("전량 중의 상태를 받지 못함 %s", type(error).__name__)
            self._retry_at = now_utc() + RETRY[0]
            return False
        self.received = begun
        return True

    def _stop(self, reason: str) -> None:
        self._stopped = True
        logging.getLogger(__name__).warning("전량 중의 상태 받기를 멈춤: %s", reason)


async def stations(factory, key, at, *, client: httpx.AsyncClient | None = None):
    """(충전소 목록, 이 시각까지의 변경을 모두 받은 때)"""
    indexed = {}
    async with client or httpx.AsyncClient(timeout=60) as client:
        recent = RecentChanges(factory, client, key, at)
        async for row in fetch(factory, client, key, recent.follow):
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
        await recent.finish()
    for (sid, cid), (stamp, status) in recent.found.items():
        with suppress(KeyError):
            merge_status(indexed[sid]["chargers"][cid], stamp, status)
    for station in indexed.values():
        station["chargers"] = list(station["chargers"].values())
    items = [summary(s) for s in indexed.values()]
    if items:
        items[0].update(full_collected_at=at.isoformat(), full_count=len(items))
    return items, recent.received
