"""유가 자료에 오래 나오지 않은 주유소 판정. 숨김과 표시는 소비자(PinVi)가 정한다.

수집이 멈추거나 일부만 된 날을 "안 나온 날"로 세면 멀쩡한 주유소를 숨기게 된다. 그래서 전국을 다 모은 KST 날짜만 센다.
수집 기록의 `success`로는 가릴 수 없다. 2026-10-19~12-22의 성공 138회 중 9회는 약 5,800곳(보통 11,780~11,860곳)만 모았다.

근거는 유가 저장과 같은 트랜잭션에서 남기는 `raw_api_responses`의 건수 행이다(`TransportCollectionService._collect_fuel`).
이 행을 지우거나 `collected_at`·`station_count`를 빼면 판정이 `insufficient_history`로 바뀐다.
"""

import json
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import now_utc, serialize_utc
from app.models import FuelStation, RawApiResponse
from app.services.transport_collection import OPINET_SOURCE

KST = ZoneInfo("Asia/Seoul")
#: 마지막으로 본 날 뒤로 완전한 날이 이 수를 넘으면 대상이다(소유자 결정 2026-12-22).
THRESHOLD_DAYS = 90
#: 창 안에서 가장 많이 모은 회차에 견준 하한. 정상 회차의 최소는 최대의 99.3%, 일부만 모은 회차는 49%였다.
#: 폐업으로 200일 동안 줄어드는 몫(하루 1~2곳, 약 2.5%)보다 넉넉히 둔다.
FULL_RATIO = 0.95
#: 완전한 날 91일을 찾는 창. 그동안 빠진 날이 절반을 넘으면 판정하지 않는다.
WINDOW = timedelta(days=200)
#: 완전한 수집이 이보다 오래 없으면 지금 상태를 모른다.
MAX_FULL_COLLECTION_AGE = timedelta(days=3)
#: 한 회차를 끝으로 함께 사라진 수의 상한. 폐업은 회차당 0~4곳이었다. 넘으면 원천의 ID나 지역 구성이 바뀐 것으로 본다.
MASS_LIMIT = 100


class Collection(NamedTuple):
    collected_at: datetime
    station_count: int


def full_collections(collections: Iterable[Collection]) -> list[Collection]:
    rows = sorted(collections)
    floor = max((row.station_count for row in rows), default=0) * FULL_RATIO
    return [row for row in rows if row.station_count >= floor]


def kst_day(value: datetime) -> date:
    return serialize_utc(value).astimezone(KST).date()


async def _collections(session: AsyncSession, now: datetime) -> list[Collection]:
    result = []
    for body in await session.scalars(select(RawApiResponse.body_text).where(
        RawApiResponse.source == OPINET_SOURCE, RawApiResponse.status_code == 200,
        RawApiResponse.received_at >= now - WINDOW,
    )):
        try:
            row = json.loads(body)
            result.append(Collection(serialize_utc(datetime.fromisoformat(row["collected_at"])), int(row["station_count"])))
        except (KeyError, TypeError, ValueError):
            continue
    return result


async def unobserved_stations(session: AsyncSession, *, now: datetime | None = None) -> dict:
    """판정과 대상 목록. 판정할 수 없으면 `unknown`과 빈 목록을 준다."""
    now = now or now_utc()
    full = full_collections(await _collections(session, now))
    days = sorted({kst_day(row.collected_at) for row in full})
    reason = None
    if not full:
        reason = "no_collection"
    elif now - full[-1].collected_at > MAX_FULL_COLLECTION_AGE:
        reason = "collection_stale"
    elif len(days) <= THRESHOLD_DAYS:
        reason = "insufficient_history"
    evaluation = dict(
        status="unknown" if reason else "ok", reason=reason, threshold_days=THRESHOLD_DAYS,
        last_full_collection_at=full[-1].collected_at if full else None, evaluated_at=now,
    )
    if reason:
        return dict(evaluation=evaluation, items=[])

    station = FuelStation
    opinet = (station.source == OPINET_SOURCE, station.source_station_id.is_not(None))
    # 뒤로 완전한 날이 90일을 넘으려면 마지막 관측일이 뒤에서 91번째 완전한 날보다 앞이어야 한다.
    before = datetime.combine(days[-(THRESHOLD_DAYS + 1)], datetime.min.time(), KST)
    rows = (await session.execute(select(
        station.source_station_id, station.name, station.sido_value, station.sigungu_value, station.last_seen_at,
    ).where(*opinet, station.last_seen_at < before).order_by(station.id))).all()
    collected = {tuple(row) for row in await session.execute(select(station.sido_value, station.sigungu_value).where(
        *opinet, station.last_seen_at >= full[-1].collected_at).distinct())}
    cohorts = Counter(row.last_seen_at for row in rows)
    items = []
    for row in rows:
        reason = None
        if (row.sido_value, row.sigungu_value) not in collected:
            reason = "region_not_collected"
        elif cohorts[row.last_seen_at] > MASS_LIMIT:
            reason = "mass_disappearance"
        items.append(dict(
            natural_key=row.source_station_id.strip(), name=row.name,
            status="unknown" if reason else "check_required", reason=reason, last_seen_at=serialize_utc(row.last_seen_at),
        ))
    return dict(evaluation=evaluation, items=items)
