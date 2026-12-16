"""휴게소 추천 후보 조회와 월별 갱신. 호출자가 각 호출 후 커밋하고 외부 요청은 트랜잭션 밖에서 한다."""

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import groupby

from kortravelcommon.ai_search import ChoiceMatch
from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import serialize_utc
from app.models import RestAreaCode, RestAreaFoodMenu, RestAreaMenuPick, TransportCollectionState
from app.services.rest_area_collection import REST_AREA_FOOD_SOURCE

CLAIM_TTL = timedelta(minutes=15)


@dataclass(frozen=True)
class MenuCandidate:
    std_rest_code: str
    name: str
    route_name: str | None
    direction: str | None
    menus: tuple[str, ...]
    guidance: frozenset[str] = frozenset()


def recommendation_names(rows: Iterable[tuple[str, int | None]]) -> tuple[dict[str, str], frozenset[str]]:
    """0원 매장 안내는 추천에서만 제외한다. 가격 미상이나 같은 이름의 판매 행은 유지한다."""
    available: dict[str, str] = {}
    guidance = set()
    for raw, price in rows:
        name = raw.strip()
        if not name:
            continue
        key = unicodedata.normalize("NFC", name)
        if price == 0:
            guidance.add(key)
        else:
            available[key] = name
    return available, frozenset(guidance.difference(available))


async def list_candidates(session: AsyncSession) -> list[MenuCandidate]:
    """0615 코드와 0502 메뉴가 함께 저장된 마지막 성공 세대를 한 문장에서 읽는다."""
    code, menu, state = RestAreaCode, RestAreaFoodMenu, TransportCollectionState
    rows = await session.execute(
        select(code.std_rest_code, code.name, code.route_name, code.direction, menu.food_name, menu.price)
        .select_from(code)
        .join(state, state.source == code.source)
        .join(menu, (menu.source == code.source) & (menu.std_rest_code == code.std_rest_code))
        .where(
            code.source == REST_AREA_FOOD_SOURCE,
            code.last_seen_at == state.last_success_at,
            menu.last_seen_at == state.last_success_at,
            # 0502에만 있어 수집기가 보완한 휴게소는 분류가 없다. 앱 노출 여부는 판매 여부가 아니다.
            or_(code.facility_class.is_(None), code.facility_class == "rest_area"),
        )
        .order_by(code.std_rest_code)
    )
    candidates = []
    for (std_rest_code, name, route_name, direction), group in groupby(rows, key=lambda row: row[:4]):
        menus, guidance = recommendation_names((row.food_name, row.price) for row in group)
        if menus:
            candidates.append(MenuCandidate(
                std_rest_code, name, route_name, direction, tuple(sorted(menus.values())), guidance,
            ))
    return candidates


async def claim(session: AsyncSession, code: str, month: date, now: datetime) -> bool:
    """코드별로 한 작업만 선점한다. 재시도는 새 시각을 쓰고 완료한 달보다 과거로 되돌리지 않는다."""
    pick = RestAreaMenuPick
    month = month.replace(day=1)
    now = serialize_utc(now)
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(pick).values(std_rest_code=code, menus=[], claim_month=month, claimed_at=now)
    statement = statement.on_conflict_do_update(
        index_elements=[pick.std_rest_code],
        set_={"claim_month": month, "claimed_at": now},
        where=(
            or_(pick.completed_month.is_(None), pick.completed_month < month)
            & (pick.claimed_at < now)
            & or_(pick.claim_month.is_(None), (pick.claim_month <= month) & (pick.claimed_at <= now - CLAIM_TTL))
        ),
    )
    return await session.scalar(statement.returning(pick).execution_options(populate_existing=True)) is not None


async def finish(
    session: AsyncSession, code: str, month: date, claimed_at: datetime,
    menus: tuple[ChoiceMatch | str, ...] | None,
) -> bool:
    """현재 선점자만 해제한다. 실패(None)는 기존 결과 유지, 빈 성공(())은 이전 추천을 비우고 월 완료."""
    pick = RestAreaMenuPick
    month = month.replace(day=1)
    # 만료는 재선점 허용 시점이다. 다른 작업이 재선점했다면 이전 작업은 성공·실패 모두 반영하지 않는다.
    statement = update(pick).where(
        pick.std_rest_code == code, pick.claim_month == month, pick.claimed_at == serialize_utc(claimed_at),
    ).values(claim_month=None)
    if menus is not None:
        picks = [
            item if isinstance(item, str) else {"name": item.name, "matched": item.matched}
            for item in menus
        ]
        statement = statement.values(menus=picks, completed_month=month)
    return await session.scalar(statement.returning(pick).execution_options(populate_existing=True)) is not None
