"""충전소 게시와 조회에서 공유하는 충전기 집계·시각 검증."""

from datetime import datetime, timedelta

from app.core.time_utils import SEOUL_TZ

STATION_ID = r"^[A-Za-z0-9_-]{1,64}$"
CHARGER_KIND = r"^[0-9]{1,3}$"
CHARGER_STATUS = r"^[0-9]{1,2}$"
#: 원천과 우리 시계의 차이로 봐줄 만큼. 더 앞선 시각은 버린다.
CLOCK_SKEW = timedelta(minutes=5)


def summary(station):
    chargers = station["chargers"]
    station.update(
        total=len(chargers),
        available=sum(c["status"] == "2" for c in chargers),
        max_kw=max((c["kw"] for c in chargers if c["kw"] is not None), default=None),
    )
    return station


def valid_stamp(value):
    """한국 시각 14자리. 틀리거나 앞날이면 빈 글이다. 더 늦은 시각을 남기므로 앞날을 받으면 그 충전기의 상태가 굳는다."""
    if value and len(value) == 14 and value.isascii() and value.isdigit():
        try:
            if datetime.strptime(value, "%Y%m%d%H%M%S") <= datetime.now(SEOUL_TZ).replace(tzinfo=None) + CLOCK_SKEW:
                return value
        except ValueError:
            pass
    return ""


#: 속도 구분. 자리가 `ev_charger_status.speed`의 값이다. 0은 출력을 모르는 충전기다.
SPEEDS = ("unknown", "slow", "fast", "rapid")

#: 활용가이드 v1.25의 코드표.
KIND_NAMES = {
    "01": "DC차데모", "02": "AC완속", "03": "DC차데모+AC3상", "04": "DC콤보", "05": "DC차데모+DC콤보",
    "06": "DC차데모+AC3상+DC콤보", "07": "AC3상", "08": "DC콤보(완속)", "09": "NACS", "10": "DC콤보+NACS",
    "11": "DC콤보2(버스전용)",
}
STATUS_NAMES = {
    "0": "알 수 없음", "1": "통신 이상", "2": "충전 대기", "3": "충전 중", "4": "운영 중지", "5": "점검 중", "6": "예약 중", "9": "상태 미확인",
}


def speed_level(kw) -> int:
    """40kW 미만은 완속, 100kW 미만은 급속, 그 위는 초급속."""
    return 0 if kw is None else 1 if kw < 40 else 2 if kw < 100 else 3


def speed_name(kw) -> str | None:
    level = speed_level(kw)
    return SPEEDS[level] if level else None
