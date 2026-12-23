"""여객선 제원을 배마다 따로 갱신한다.

날마다 운항예보와 운항상태에서 배를 확인하고, 한 번도 받지 못한 배를 하루 호출 한도 안에서 먼저 받은 다음 물어본 지 가장 오래된 배를 정한 수만큼
다시 받는다. 받은 배는 바로 commit한다. 실패한 배는 옛 값을 그대로 두고 순서만 뒤로 가므로 다음 배를 막지 않는다.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from kric import KricNetworkError, KricRateLimitError, KricServerError
from sqlalchemy import func, select

from app.core.time_utils import now_utc, serialize_utc
from app.models import FerryVesselSpec as Spec
from app.services.mobility_progress import DailyLimitReached

#: 운항예보와 운항상태에 이만큼 나오지 않은 배는 묻지도 보이지도 않는다. 행은 지우지 않아 다시 나오면 옛 값부터 보인다.
#: 하루 운항하지 않거나 철에만 다니는 배를 바로 빼지 않기 위한 기간이다.
UNSEEN_AFTER = timedelta(days=90)
#: 한 번도 받지 못한 배를 먼저 묻는 횟수. 이만큼 실패하면 공급자에 제원이 없는 배로 보고 다른 배와 같은 순서로 묻는다.
FIRST_ATTEMPTS = 3
#: 한 실행에서 이만큼 이어서 받지 못하면 멈춘다. 공급자가 고장 난 날 하루 호출을 다 쓰지 않는다.
STOP_AFTER = 10

Fetch = Callable[[int, str], Awaitable[list[dict]]]


class SpecsUnavailable(RuntimeError):
    """물어본 배 가운데 하나도 받지 못했다."""


async def current(session) -> list[Spec]:
    """운항예보나 운항상태에 최근 나온 배. 기준은 마지막 목록 확인이라 수집이 멈춰도 자료가 사라지지 않는다."""
    latest = await session.scalar(select(func.max(Spec.last_seen_at)))
    if latest is None:
        return []
    return list(await session.scalars(
        select(Spec).where(Spec.last_seen_at >= serialize_utc(latest) - UNSEEN_AFTER).order_by(Spec.vessel_name, Spec.vessel_code)))


async def listed(session) -> list[dict]:
    """받은 제원. `collected_at`은 그 배의 제원을 받은 시각이다."""
    return [{**row.payload, "collected_at": serialize_utc(row.collected_at)}
            for row in await current(session) if row.payload is not None]


async def see(factory, vessels: dict[str, set[str]], at: datetime, check_owner) -> None:
    """`at`에 확인한 배를 목록에 더한다. 더 늦게 확인한 배의 이름과 시각은 되돌리지 않는다. 목록에서 배를 지우지 않는다."""
    async with factory.begin() as session:
        known = {row.vessel_code: row for row in await session.scalars(select(Spec))}
        for name, codes in vessels.items():
            for code in codes:
                row = known.get(code)
                if row is None:
                    row = known[code] = Spec(vessel_code=code, failures=0)
                    session.add(row)
                elif serialize_utc(row.last_seen_at) > serialize_utc(at):
                    continue
                row.vessel_name, row.last_seen_at = name, at
        if check_owner is not None:
            check_owner()


def _queue(rows: list[Spec], per_day: int) -> tuple[list[str], list[str]]:
    """먼저 받을 배와 이번에 돌 배의 이름. 제원은 이름으로 물으므로 이름이 같은 배는 한 번에 받는다."""
    groups: dict[str, list[Spec]] = {}
    for row in rows:
        groups.setdefault(row.vessel_name, []).append(row)

    def asked(name: str):
        times = [serialize_utc(row.attempted_at) for row in groups[name] if row.attempted_at is not None]
        return (len(times) == len(groups[name]), min(times).timestamp() if times else 0.0, name)

    first = {name for name, group in groups.items()
             if any(row.payload is None and row.failures < FIRST_ATTEMPTS for row in group)}
    return sorted(first, key=asked), sorted(set(groups) - first, key=asked)[:per_day]


async def _save(factory, name: str, found: dict[str, dict], check_owner) -> int:
    """그 이름의 배에 결과를 적고 받은 배의 수를 준다. 받지 못한 배는 제원과 받은 시각을 그대로 둔다."""
    now, saved = now_utc(), 0
    async with factory.begin() as session:
        for row in await session.scalars(select(Spec).where(Spec.vessel_name == name)):
            row.attempted_at = now
            if row.vessel_code in found:
                row.payload, row.collected_at, row.failures = found[row.vessel_code], now, 0
                saved += 1
            else:
                row.failures += 1
        # 종료된 실행이 새 실행의 값을 덮지 않게 commit 전에 다시 확인한다.
        if check_owner is not None:
            check_owner()
    return saved


async def refresh(factory, vessels: dict[str, set[str]], fetch: Fetch, *, at: datetime, per_day: int,
                  check_owner=None, log=None) -> dict[str, int | bool]:
    """`vessels`(이름 → 선박 코드)를 목록에 더하고 이번 차례의 배를 받는다."""
    log = log or logging.getLogger(__name__)
    await see(factory, vessels, at, check_owner)
    async with factory() as session:
        first, turn = _queue(await current(session), per_day)
    received = failed = in_a_row = 0
    limited, error = False, None
    for ordinal, name in enumerate([*first, *turn], 1):
        try:
            rows = await fetch(ordinal, name)
        except (DailyLimitReached, KricRateLimitError) as reached:
            # 공급자가 한도 오류를 냈는데 하나도 받지 못했으면 실패로 둔다. 매일 같은 자리에서 막히는 것을 숨기지 않는다.
            if isinstance(reached, KricRateLimitError) and not received:
                raise
            limited = True
            break
        except (KricServerError, KricNetworkError, ValueError) as problem:
            error, rows = error or problem, []
        # 이름이 비슷한 다른 배의 행은 버린다. 같은 코드가 두 번 오면 어느 쪽인지 알 수 없어 받지 않은 것으로 본다.
        codes = [row.get("vessel_code") for row in rows]
        saved = await _save(factory, name, {
            code: row for code, row in zip(codes, rows, strict=True) if code and codes.count(code) == 1}, check_owner)
        if saved:
            received, in_a_row = received + saved, 0
            continue
        failed, in_a_row = failed + 1, in_a_row + 1
        log.warning("KOMSA specs vessel_index=%d reason=not_received", ordinal)
        if in_a_row >= STOP_AFTER:
            break
    async with factory() as session:
        rows = await current(session)
    # 제원이 없는 것으로 본 배만 물은 날은 받은 것이 없어도 정상이다.
    if failed and not received and (first or any(row.payload is not None for row in rows if row.vessel_name in turn)):
        raise error or SpecsUnavailable("여객선 제원을 하나도 받지 못했습니다.")
    waiting, _ = _queue(rows, 0)
    return {"received": received, "failed_vessels": failed, "waiting_vessels": len(waiting),
            "missing_vessels": sum(row.payload is None for row in rows), "total": len(rows), "daily_limit_reached": limited}
