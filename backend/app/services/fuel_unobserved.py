"""유가 자료에 오래 나오지 않은 주유소 판정. 숨김과 표시는 소비자(PinVi)가 정한다.

수집이 멈추거나 일부만 된 날을 "안 나온 날"로 세면 멀쩡한 주유소를 숨기게 된다. 그래서 전국을 다 모은 KST 날짜만 센다.
수집 기록의 `success`로는 가릴 수 없다. 2026-10-19~12-22의 성공 138회 중 9회는 약 5,800곳(보통 11,780~11,860곳)만 모았다.

근거는 유가 저장과 같은 트랜잭션에서 남기는 `raw_api_responses`의 건수 행이다(`TransportCollectionService._collect_fuel`).
이 행을 지우거나 `collected_at`·`station_count`를 빼면 새 수집을 세지 못해 `collection_stale`, 모두 사라지면 `no_collection`이 된다.

- `last_seen_at`은 전국 수집만 바꾼다. 수동 가격 새로고침(`fuel_manual_refresh`)은 바꾸지 않으므로 관측으로 치지 않는다.
- 하한은 창 안의 최대와 견준다. 200일 넘게 일부만 모으면 그 수가 최대가 되어 전체 상태는 `ok`다. 그때는 지역·탭 검사만 남아
  모으지 못한 곳을 걸러 낸다.
- 지역·탭 검사는 마지막 완전한 수집만 본다. 오래 비었던 탭이 돌아온 바로 그 회차에 우연히 빠진 주유소는 다음 회차에 다시 보일 때까지 대상이 된다.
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
#: 마지막 관측일(KST)이 같은 수의 상한. 2026-10-20~12-22에 실제로 사라진 곳은 하루 최대 5곳이라 네 배로 둔다. 넘으면 폐업이 아니라
#: 원천의 ID·지역 구성이나 수집이 바뀐 것으로 본다. 회차로 묶으면 한 번에 빠진 곳이 여러 회차로 나뉘어 상한을 피한다.
MASS_LIMIT = 20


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
    """판정과 두 목록. `items`는 숨겨도 되는 곳만, `undetermined`는 오래 안 나왔지만 판정하지 못한 곳이다."""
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
        return dict(evaluation=evaluation | dict(item_count=0, undetermined_count=0), items=[], undetermined=[])

    station = FuelStation
    opinet = (station.source == OPINET_SOURCE, station.source_station_id.is_not(None))
    # 뒤로 완전한 날이 90일을 넘으려면 마지막 관측일이 뒤에서 91번째 완전한 날보다 앞이어야 한다.
    before = datetime.combine(days[-(THRESHOLD_DAYS + 1)], datetime.min.time(), KST)
    rows = (await session.execute(select(
        station.source_station_id, station.name, station.sido_value, station.sigungu_value, station.source_kinds,
        station.last_seen_at,
    ).where(*opinet, station.last_seen_at < before).order_by(station.id))).all()
    # 원천은 주유소와 LPG 탭을 따로 조회한다. 한 탭만 비어도 그 탭의 주유소는 판정하지 못한다.
    collected = {(row.sido_value, row.sigungu_value, tab) for row in await session.execute(select(
        station.sido_value, station.sigungu_value, station.source_kinds,
    ).where(*opinet, station.last_seen_at >= full[-1].collected_at)) for tab in row.source_kinds}
    cohorts = Counter(kst_day(row.last_seen_at) for row in rows)
    items, undetermined = [], []
    for row in rows:
        item = dict(natural_key=row.source_station_id.strip(), name=row.name, last_seen_at=serialize_utc(row.last_seen_at))
        if not row.source_kinds or any(
            (row.sido_value, row.sigungu_value, tab) not in collected for tab in row.source_kinds
        ):
            undetermined.append(item | dict(reason="region_not_collected"))
        elif cohorts[kst_day(row.last_seen_at)] > MASS_LIMIT:
            undetermined.append(item | dict(reason="mass_disappearance"))
        else:
            items.append(item)
    counts = dict(item_count=len(items), undetermined_count=len(undetermined))
    return dict(evaluation=evaluation | counts, items=items, undetermined=undetermined)
