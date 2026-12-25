"""항구 시간표의 출발편에 KOMSA 운항예보를 붙인다. 저장된 자료만 읽는다.

시간표(TAGO)와 예보(KOMSA)에는 함께 쓰는 번호가 없다. 출발 항구의 KOMSA 코드, 배 이름, 분까지의 출발 시각이 모두 같고 후보가 하나일
때만 붙인다. 하나라도 다르면 `unknown`이다. 예보는 항로의 처음 항구만 적으므로 중간 기항지의 출발편은 대부분 `unknown`이다.
"""

import re
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import SEOUL_TZ, serialize_utc
from app.models import MobilityRecord
from app.services.mobility_collection import forecast_decision, text
from app.services.rail_maritime_collection import MARITIME_SOURCE, PORT_LINKS

FORECAST_SOURCE_NAME = "한국해양교통안전공단 운항예보"
#: 예보가 짝 표와 다른 코드를 쓰는 항구. 좌표를 정하는 짝(`ferry_port_codes.csv`)은 바꾸지 않고 예보를 찾을 때만 함께 본다.
#: 2026-12-23 자료에서 배 이름과 출발 시각이 모두 같은 편을 확인한 코드다.
EXTRA_CODES = {
    "SEA10090": ("G000",),  # 제주도 = 제주
    "SEA10110": ("D015",),  # 덕적도_진리 = 덕적(진리와 좌표가 같다)
    "SEA40020": ("L050",),  # 삼천포신항 = 삼천포
    "SEA43011": ("M074",),  # 포항영일만 = 영일만신항
    "SEA95310": ("L051",),  # 사량_금평 = 사량
    "SEA97360": ("G000",),  # 제주국제 = 제주
}


def port_codes(source: str, port_id: str) -> tuple[str, ...]:
    if source != MARITIME_SOURCE:
        return ()
    link = PORT_LINKS.get(port_id)
    return tuple(dict.fromkeys((*((link.komsa_code,) if link else ()), *EXTRA_CODES.get(port_id, ()))))


def vessel_key(name: str | None) -> str:
    """두 원천의 표기 차이만 없앤다: 띄어쓰기, 붙임표, 괄호 설명, 끝의 "호"."""
    return re.sub(r"\([^)]*\)|[\s\-]", "", name or "").removesuffix("호")


def _status(row: dict) -> str:
    try:
        operating = forecast_decision(row)
    except ValueError:
        return "unknown"
    label = text(row.get("operation_type_name"))
    if operating is None and label == "비운" and text(row.get("non_operation_reason_name")):
        # 비운항 표시(`non_operation_flag`)가 빠진 채 오는 "비운"이 있다. 2026-12-25 예보에서 표시가 있는 "비운"은 모두 비운항이었고
        # 운항으로 표시된 "비운"은 없었다. 비운항 사유까지 있을 때만 비운항으로 본다.
        return "not_operating"
    if operating is None:
        return "unknown"
    if not operating:
        # 구분은 운항인데 결항 표시가 함께 온 편은 어느 쪽이 맞는지 모른다.
        return "unknown" if label in ("정상", "증회", "증선") else "not_operating"
    # 지연이나 운항 여부를 검토 중인 편은 뜬다고 하지 않는다.
    return "unknown" if "Y" in (row.get("delay_flag"), row.get("review_flag")) else "operating"


async def saved(session: AsyncSession, day: date, codes: tuple[str, ...]) -> tuple[datetime | None, dict[tuple[str, str], dict | None]]:
    """`(예보를 받은 시각, {(배, HHMM): 예보})`. 그날의 예보가 없으면 시각이 None이다. 후보가 여럿이면 값이 None이다."""
    stamp = day.strftime("%Y%m%d")
    forecast_date = MobilityRecord.payload["forecast_date"].as_string()
    at = await session.scalar(select(MobilityRecord.collected_at).where(
        MobilityRecord.dataset == "forecast", forecast_date == stamp).limit(1))
    if at is None:
        return None, {}
    found: dict[tuple[str, str], dict | None] = {}
    for row in await session.scalars(select(MobilityRecord.payload).where(
            MobilityRecord.dataset == "forecast", forecast_date == stamp,
            MobilityRecord.payload["departure_port_code"].as_string().in_(codes))):
        key = vessel_key(row.get("vessel_name")), text(row.get("departure_time")).zfill(4)
        found[key] = None if key in found else row
    return serialize_utc(at), found


async def attach(session: AsyncSession, source: str, port_id: str, day: date, departures: list[dict]) -> dict:
    """출발편마다 `forecast_status`와 `forecast_reason`을 더하고, 예보의 시각과 출처를 준다."""
    at, found = await saved(session, day, port_codes(source, port_id))
    keys = [(vessel_key(row["vessel_name"]), row["departure_time"].astimezone(SEOUL_TZ).strftime("%H%M")) for row in departures]
    for row, key in zip(departures, keys, strict=True):
        # 시간표에서 두 배가 같은 열쇠가 되면 어느 배의 예보인지 알 수 없다.
        forecast = found.get(key) if key[0] and keys.count(key) == 1 else None
        status = _status(forecast) if forecast else "unknown"
        reason = None
        if status == "not_operating":
            reason = text(forecast.get("control_reason_name")) or text(forecast.get("non_operation_reason_name")) or None
        row.update(forecast_status=status, forecast_reason=reason)
    return dict(forecast_collected_at=at, forecast_source_name=FORECAST_SOURCE_NAME if at else None)
