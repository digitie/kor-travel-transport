"""PinVi가 직접 읽는 여객선 항구 목록과 항구별 계획 시간표. 저장된 자료만 읽는다.

시간표는 계획일 뿐 운항 여부가 아니다. 결항·통제는 이 원천에 없어 `operation_status_basis`로 그 사실을 알린다. 따로 받는 운항예보는
같은 편이 확실할 때만 출발편에 붙인다(`ferry_forecast`).
도착 시각은 내보내지 않는다. 원천은 목적지가 여럿인 출발편에 목적지와 상관없이 도착 시각 하나를 준다(2026-12-23 운영 1,004편 전부).
"""

import logging
from datetime import date, datetime, timedelta
from time import monotonic
from uuid import NAMESPACE_URL, uuid5

from kortravelcommon.feature.category import PlaceCategoryCode
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import SEOUL_TZ, now_utc, serialize_utc, to_seoul
from app.models import FerryPort, FerryTimetableSnapshot
from app.services import ferry_forecast, ferry_supplement
from app.services.rail_maritime_collection import (
    MARITIME_SOURCE,
    PORT_BUILDING_SOURCE,
    PORT_UNCONFIRMED_SOURCES,
    port_table,
)
from app.transport_index import Index, NearBatch
from app.transport_records import clean, coordinate

logger = logging.getLogger(__name__)
SOURCE_NAME = "국내선박운항정보"
DATASET = "ferry_ports"
#: 항구 목록은 사흘마다 다시 받는다(`maritime_reference_collection_job_schedule`).
PORTS_MAX_AGE = timedelta(days=8)
#: 오늘 시간표는 날마다 다시 받고, 내일 이후는 처음 한 번만 받는다.
TODAY_MAX_AGE = timedelta(hours=30)
LATER_MAX_AGE = timedelta(days=8)
#: 목록은 드물게 바뀐다. 항구 수(약 750)가 적어 만료되면 요청이 직접 다시 만든다.
INDEX_TTL = 300.0
#: 원천이 국내 항구와 함께 주는 외국 항구. 좌표를 채우지 않고 "확인 필요"로도 세지 않는다.
FOREIGN_PORTS = frozenset({"블라디보스톡", "사카이미나토", "이즈하라", "히타카츠", "후쿠오카"})
#: Map이 항구를 실을 때 쓴 장소 번호(2026-12-23 추출, 137곳). 저장된 여행이 이 번호를 갖고 있어 그대로 이어받는다.
MAP_IDS = port_table("ferry_port_map_ids.csv")


def port_key(source: str, port_id: str) -> str:
    """Map 장소의 `transport_ref.port_key`, `/v1/service/exports/ferry-ports`의 `natural_key`와 같다."""
    return f"{source}:{port_id}"


def feature_ids(source: str, port_id: str) -> dict:
    """항구의 장소 번호. DB가 아니라 표와 규칙에서 나와, 다시 수집하거나 DB를 새로 만들어도 같다. 규칙을 바꾸지 않는다."""
    if source == MARITIME_SOURCE and (saved := MAP_IDS.get(port_id)):
        return dict(feature_id=saved["feature_id"], previous_feature_ids=[saved["previous_feature_id"]])
    name = "kor-travel-transport:ferry-port:" + port_key(source, port_id)
    return dict(feature_id=str(uuid5(NAMESPACE_URL, name)), previous_feature_ids=[])


async def saved_departures(session: AsyncSession) -> dict[str, int]:
    """항구 → 오늘 이후 저장된 날 가운데 가장 많은 행 수(목적지마다 한 행). 시간표를 받은 적 없는 항구는 없다."""
    length = func.jsonb_array_length if session.get_bind().dialect.name == "postgresql" else func.json_array_length
    return dict((await session.execute(select(
        FerryTimetableSnapshot.departure_port_id, func.max(length(FerryTimetableSnapshot.items_json)),
    ).where(FerryTimetableSnapshot.source == MARITIME_SOURCE,
            FerryTimetableSnapshot.service_date >= to_seoul(now_utc()).date(),
            ).group_by(FerryTimetableSnapshot.departure_port_id))).all())


def _row(row, departures: int | None, retired: bool) -> dict:
    # 항만 가이드라인 좌표는 항로 안내 점이고, 추정 위치는 관리 화면에서만 추정이라고 밝혀 보인다.
    point = None if row.location_source in PORT_UNCONFIRMED_SOURCES else coordinate(row)
    place = next((found for name in ("_vworld_place", "_kakao_place")
                  if row.location_source == name[1:] and isinstance(found := (row.raw_item_json or {}).get(name), dict)), {})
    building = (row.raw_item_json or {}).get("_juso_building") if row.location_source == PORT_BUILDING_SOURCE else None
    return dict(
        # 색인의 열쇠는 `port_key`다. 내보낼 때 `ids`의 장소 번호로 바꾼다.
        feature_id=port_key(row.source, row.port_id), ids=feature_ids(row.source, row.port_id), name=row.port_name or row.port_id,
        # 색인은 `coord`만 본다. 사라진 항구는 영역·근처 검색에 나오지 않게 비워 두고 내보낼 때 채운다.
        category=PlaceCategoryCode.TRANSPORT_FERRY_TERMINAL.value, coord=None if retired else point, last_coord=point,
        retired_at=serialize_utc(row.last_seen_at) if retired else None,
        coord_source=row.location_source if point else None,
        address={"jibun": clean(place.get("address")), "road": clean((building or {}).get("road_address"))} if point else {},
        has_departures=None if departures is None else departures > 0,
    )


async def build_ports(session: AsyncSession) -> Index | None:
    """받은 적 있는 항구 전부. 마지막 목록에 없는 항구도 저장된 여행이 열리도록 남긴다. 받은 적이 없으면 None."""
    seen = await session.scalar(select(func.max(FerryPort.last_seen_at)).where(FerryPort.source == MARITIME_SOURCE))
    if seen is None:
        return None
    rows = (await session.scalars(select(FerryPort).where(FerryPort.source == MARITIME_SOURCE))).all()
    departures = await saved_departures(session)
    return Index(DATASET, serialize_utc(seen), [
        _row(row, departures.get(row.port_id), row.last_seen_at < seen) for row in rows])


class FerryPorts:
    def __init__(self) -> None:
        self.index: Index | None = None

    async def page(self, session: AsyncSession, selection) -> tuple[dict, str | None] | None:
        index = self.index
        if index is None or monotonic() - index.begun >= INDEX_TTL:
            index = await build_ports(session)
            if index is None:
                return None
            self.index = index
        selected, truncated, cursor = index.listing(selection)
        items = []
        for key, distance in selected:
            row = dict(index.by_id[key], distance_m=distance)
            row["port_key"], row["coord"] = row.pop("feature_id"), row.pop("last_coord")
            row.update(row.pop("ids"))
            items.append(row)
        age = max(0, int((now_utc() - index.stamp).total_seconds()))
        limit = int(PORTS_MAX_AGE.total_seconds())
        return dict(items=items, truncated=truncated, freshness=dict(
            dataset="transport." + DATASET, generation=index.generation, source_collected_at=index.stamp,
            loaded_at=index.loaded, age_seconds=age, max_age_seconds=limit, stale=age > limit,
            item_count=len(index.keys),
        )), cursor


def page_size(selection) -> int:
    return selection.limit if isinstance(selection, NearBatch) else selection[0]


def _fare(value) -> int | None:
    """0은 무료인지 자료가 없는 것인지 원천이 알려 주지 않아 null로 준다."""
    text = str(value or "").strip()
    return int(text) or None if text.isascii() and text.isdigit() else None


def departures(items: list[dict]) -> list[dict]:
    """목적지마다 한 줄인 원천을 출발편(같은 배, 같은 시각)으로 묶는다. 원천에 기항 순서가 없어 목적지는 이름순이다."""
    grouped: dict[tuple[datetime, str], dict[str, int | None]] = {}
    skipped = 0
    for item in items:
        try:
            at = datetime.strptime(str(item.get("departure_planned_time") or ""), "%Y%m%d%H%M").replace(tzinfo=SEOUL_TZ)
        except ValueError:
            skipped += 1
            continue
        vessel, destination = clean(item.get("vessel_name")) or "", clean(item.get("arrival_port_name"))
        found = grouped.setdefault((at, vessel), {})
        if destination:
            found[destination] = found.get(destination) or _fare(item.get("fare"))
    if skipped:
        logger.warning("출발 시각을 읽지 못한 여객선 시간표 %s행", skipped)
        if not grouped:
            # 자료가 있는데 하나도 읽지 못했다. "출발편 없음"으로 보이면 안 된다.
            raise ValueError("여객선 시간표 형식 오류")
    return [dict(departure_time=at, vessel_name=vessel or None,
                 destinations=[dict(port_name=name, fare_krw=fare) for name, fare in sorted(found.items())])
            for (at, vessel), found in sorted(grouped.items())]


async def timetable(session: AsyncSession, key: str, day: date, *, now: datetime | None = None) -> dict | None:
    """그날의 계획 출발편. 항구가 없으면 None."""
    source, _, port_id = key.partition(":")
    port = await session.scalar(select(FerryPort).where(FerryPort.source == source, FerryPort.port_id == port_id))
    if port is None:
        return None
    now = now or now_utc()
    saved = await session.scalar(select(FerryTimetableSnapshot).where(
        FerryTimetableSnapshot.source == source, FerryTimetableSnapshot.departure_port_id == port_id,
        FerryTimetableSnapshot.service_date == day))
    rows = departures(saved.items_json) if saved else []
    collected = serialize_utc(saved.collected_at) if saved else None
    forecast = await ferry_forecast.attach(session, source, port_id, day, rows)
    notices = await ferry_supplement.annotate(session, source, port_id, port.port_name or port_id, rows)
    limit = TODAY_MAX_AGE if day <= to_seoul(now).date() else LATER_MAX_AGE
    return dict(
        port_key=port_key(source, port_id), **feature_ids(source, port_id), port_name=port.port_name or port_id, service_date=day,
        status="not_collected" if saved is None else "available" if rows else "no_departures",
        collected_at=collected, stale=collected is not None and now - collected > limit,
        source_name=SOURCE_NAME, operation_status_basis="timetable_only", **forecast, **notices, departures=rows,
    )


async def supplement(session: AsyncSession, key: str) -> dict | None:
    """항구에 덧붙이는 기항 항로, 월별 운항, 시설. 항구가 없으면 None."""
    source, _, port_id = key.partition(":")
    port = await session.scalar(select(FerryPort).where(FerryPort.source == source, FerryPort.port_id == port_id))
    if port is None:
        return None
    return dict(port_key=port_key(source, port_id), port_name=port.port_name or port_id,
                **await ferry_supplement.port_supplement(session, source, port_id))
