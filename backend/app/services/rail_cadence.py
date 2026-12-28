"""일반철도 시간표와 철도역 기준정보의 정기 수집 주기. 사용자 조회 캐시와는 별개다."""
from datetime import datetime, timedelta

from app.core.time_utils import serialize_utc, to_seoul

GENERAL_TIMETABLE_INTERVAL = timedelta(days=3)
STATION_REFERENCE_INTERVAL = timedelta(days=15)
# 이전과 같이 세 번의 수집 주기가 지나면 오래된 자료로 표시한다.
STATION_REFERENCE_MAX_AGE = STATION_REFERENCE_INTERVAL * 3


def next_rail_due_at(previous: datetime, interval: timedelta) -> datetime:
    """DB 시각은 UTC로 읽고 한국 날짜로 주기만큼 지난 날의 자정부터 허용한다."""
    local = to_seoul(serialize_utc(previous))
    return (local + interval).replace(hour=0, minute=0, second=0, microsecond=0)


def next_timetable_due_at(last_attempt: datetime, last_success: datetime | None) -> datetime:
    """실패는 당일 중복만 막고, 성공한 시간표는 3일 주기를 보장한다."""
    tomorrow = next_rail_due_at(last_attempt, timedelta(days=1))
    if last_success is None:
        return tomorrow
    return max(tomorrow, next_rail_due_at(last_success, GENERAL_TIMETABLE_INTERVAL))
