"""역사 편의시설 파일 수집: 이름 연결, 월간 확인, 게시하지 않는 조건, 못 이은 역 수."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kric import (
    STATION_AMENITY_DATASETS, KricFileDatasetInfo, KricNetworkError, KricRateLimitError, KricSchemaDriftError, StationAmenity,
    StationAmenityFile,
)
from sqlalchemy import select

from app.db.session import create_engine_and_session_factory, init_database
from app.models import CollectionRun, RailAmenityFile, RailAmenityStation, RailStationReference, RawApiResponse, ReferenceExportState
from app.services import rail_amenity_collection
from app.services.rail_amenity_collection import RailAmenityCollectionService
from app.services.rail_amenity_names import amenity_station_key, unique_station_keys

START = datetime(2027, 1, 1, 19, 20, tzinfo=UTC)
TOILET = 941
#: (운영기관, 노선, 역명): 우리 철도역 자료의 실제 표기.
STATIONS = [
    ("공항철도", "공항철도선", "서울역"), ("코레일", "1호선", "서울역"), ("서울교통공사", "9호선", "언주"),
    ("서울시메트로9호선㈜", "9호선", "신논현"), ("서울교통공사", "4호선", "불암산"), ("코레일", "수인분당선", "안산"),
    ("코레일", "수인선", "안산역"), ("코레일", "분당선", "도곡역"), ("서울교통공사", "3호선", "도곡"),
    ("부산교통공사", "2호선", "경성대ㆍ부경대(동명대학교)"), ("용인경전철", "에버라인", "시청·용인대"),
    ("우이신설도시철도㈜", "우이신설선", "성신여대입구"), ("의정부경전철", "의정부", "의정부시청"),
]


def _keys():
    return unique_station_keys(("|".join(station), *station) for station in STATIONS)


@pytest.mark.parametrize(("file_name", "expected"), [
    (("공항철도", "공항철도선", "서울역"), "공항철도|공항철도선|서울역"),
    (("한국철도공사", "1호선", "서울"), "코레일|1호선|서울역"),
    # 파일은 회사 하나로, 우리 자료는 두 회사로 적은 노선.
    (("서울9호선", "9호선", "언주"), "서울교통공사|9호선|언주"),
    (("서울시메트로9호선(주)", "9호선", "신논현역"), "서울시메트로9호선㈜|9호선|신논현"),
    (("서울교통공사", "4호선", "당고개"), "서울교통공사|4호선|불암산"),
    (("코레일", "수인분당선", "도곡"), "코레일|분당선|도곡역"),
    (("부산교통공사", "2호선", "경성대·부경대"), "부산교통공사|2호선|경성대ㆍ부경대(동명대학교)"),
    (("용인경전철", "에버라인", "시청∙용인대"), "용인경전철|에버라인|시청·용인대"),
    (("우이신설경전철", "우이신설선", "성신여대입구역"), "우이신설도시철도㈜|우이신설선|성신여대입구"),
    (("의정부경전철", "의정부경전철", "의정부시청"), "의정부경전철|의정부|의정부시청"),
    # 우리 쪽 후보가 둘이거나, 노선이 다르거나, 줄임말이면 잇지 않는다.
    (("코레일", "수인분당선", "안산"), None),
    (("서울교통공사", "2호선", "도곡"), None),
    (("", "1호선", "서울역"), None),
    (("부산교통공사", "1호선", "1서면"), None),
])
def test_file_station_is_linked_only_when_one_station_has_the_name(file_name, expected):
    assert _keys().get(amenity_station_key(*file_name)) == expected


class World:
    def __init__(self, settings, monkeypatch):
        self.now, self.pages, self.downloads = START, [], []
        self.modified: dict[int, date | Exception] = {}
        self.files: dict[int, list[tuple[str, str, str]] | Exception] = {}
        self.settings = settings.model_copy(update={"rail_reference_collection_enabled": True})
        monkeypatch.setattr(rail_amenity_collection, "now_utc", lambda: self.now)

    def __call__(self, **_):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def get_dataset_info(self, *, dataset_id):
        self.pages.append(dataset_id)
        value = self.modified.get(dataset_id, date(2026, 4, 9))
        if isinstance(value, Exception):
            raise value
        return KricFileDatasetInfo(dataset_id=dataset_id, title="현황", registered_on=date(2022, 11, 14), modified_on=value)

    async def download_dataset_to_rustfs(self, store, *, dataset_id):
        self.downloads.append(dataset_id)
        return SimpleNamespace(dataset_id=dataset_id), SimpleNamespace(object_key=f"kric/{dataset_id}", checksum_sha256="0" * 64)

    def parse_station_amenities(self, download):
        rows = self.files.get(download.dataset_id, [("공항철도", "공항철도선", "서울역")] * 5)
        if isinstance(rows, Exception):
            raise rows
        dataset = STATION_AMENITY_DATASETS[download.dataset_id]
        return StationAmenityFile(
            dataset_id=dataset.dataset_id, amenity_code=dataset.code, amenity_name=dataset.name, worksheet_title="자료",
            rows=tuple(StationAmenity(
                dataset_id=dataset.dataset_id, amenity_code=dataset.code, operator_name=operator, line_name=line,
                station_name=name, location=f"위치{index}", reference_date=date(2025, 12, 31 - index) if index < 3 else None)
                for index, (operator, line, name) in enumerate(rows)))

    async def collect(self):
        self.pages, self.downloads = [], []
        service = RailAmenityCollectionService(self.settings, client_factory=self, store_factory=self, sleep=AsyncMock())
        async with self.factory() as session:
            return await service.collect(session)

    async def rows(self, model, **where):
        async with self.factory() as session:
            return (await session.scalars(select(model).filter_by(**where))).all()


@pytest.fixture
async def world(test_settings, monkeypatch):
    engine, factory = create_engine_and_session_factory(test_settings.database_url)
    await init_database(engine)
    state = World(test_settings, monkeypatch)
    state.factory = factory
    async with factory() as session:
        members = []
        for operator, line, name in STATIONS:
            place = RailStationReference(source="kric_public_file", identity_key=f"{operator}|{line}|{name}", station_name=name,
                                         operating_line_name=line, rail_operator_name=operator, first_seen_at=START, last_seen_at=START)
            session.add(place)
            await session.flush()
            members.append(place.id)
        # 역 목록에서 빠진 옛 행은 같은 이름이어도 후보가 아니다.
        session.add(RailStationReference(source="kric_public_file", identity_key="공항철도|공항철도선|옛서울역", station_name="서울역",
                                         operating_line_name="공항철도선", rail_operator_name="공항철도",
                                         first_seen_at=START, last_seen_at=START))
        session.add(ReferenceExportState(kind="rail-station", scope_key="nationwide", generation="g1", attempt_order=1,
                                         confirmed_at=START, member_ids=members, proof={"complete": True}, last_attempt_at=START))
        await session.commit()
    yield state
    await engine.dispose()


async def test_first_run_stores_every_file_and_the_next_month_downloads_only_changed_ones(world):
    result = await world.collect()
    assert (result["status"], result["stored_file_count"]) == ("success", 16)
    assert sorted(world.pages) == sorted(world.downloads) == sorted(STATION_AMENITY_DATASETS)
    [station] = await world.rows(RailAmenityStation, dataset_id=TOILET)
    assert (station.identity_key, station.reference_date) == ("공항철도|공항철도선|서울역", date(2025, 12, 29))
    assert station.items_json[0] == {"location": "위치0", "reference_date": "2025-12-31"}
    assert station.items_json[4]["reference_date"] is None

    # 같은 달의 나머지 실행은 포털을 부르지 않는다.
    world.now += timedelta(days=1)
    assert (await world.collect())["status"] == "skipped" and world.pages == []

    world.now += timedelta(days=30)
    world.modified[TOILET] = date(2027, 1, 20)
    world.files[TOILET] = [("한국철도공사", "1호선", "서울")] * 5
    result = await world.collect()
    assert (result["stored_file_count"], result["unchanged_file_count"], world.downloads) == (1, 15, [TOILET])
    [station] = await world.rows(RailAmenityStation, dataset_id=TOILET)
    assert station.identity_key == "코레일|1호선|서울역"
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert (saved.outcome, saved.modified_on, saved.row_count) == ("stored", date(2027, 1, 20), 5)


@pytest.mark.parametrize(("broken", "error"), [
    ([("공항철도", "공항철도선", "서울역")] * 3, "ROW_COUNT_DROP"),
    ([], "ROW_COUNT_DROP"),
    (KricSchemaDriftError("KRIC dataset 941 XLSX", {"location": ("상세위치",)}, ()), "KricSchemaDriftError"),
])
async def test_a_broken_file_keeps_the_old_data_and_is_not_downloaded_again(world, broken, error):
    await world.collect()
    world.now += timedelta(days=30)
    good, world.files[TOILET] = world.files.get(TOILET), broken
    world.modified[TOILET] = date(2027, 1, 20)
    result = await world.collect()
    assert (result["status"], result["error_file_count"], result["unchanged_file_count"]) == ("partial", 1, 15)
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert (saved.outcome, saved.error, saved.modified_on, saved.rejected_modified_on) == (
        "error", error, date(2026, 4, 9), date(2027, 1, 20))
    [station] = await world.rows(RailAmenityStation, dataset_id=TOILET)
    assert len(station.items_json) == 5

    # 다음 날에는 부르지 않고, 다음 달에는 수정일만 보고 같은 이유를 다시 알린다.
    world.now += timedelta(days=1)
    assert (await world.collect())["status"] == "skipped"
    world.now += timedelta(days=30)
    result = await world.collect()
    assert (result["status"], world.downloads) == ("partial", [])
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert (saved.outcome, saved.error) == ("error", error)

    # 포털이 파일을 고치면 받는다.
    world.now += timedelta(days=30)
    world.modified[TOILET] = date(2027, 3, 1)
    world.files[TOILET] = good or [("공항철도", "공항철도선", "서울역")] * 6
    assert (await world.collect())["status"] == "success" and world.downloads == [TOILET]
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert (saved.outcome, saved.error, saved.rejected_modified_on) == ("stored", None, None)


async def test_a_new_parser_reads_the_rejected_file_again(world, monkeypatch):
    world.files[TOILET] = KricSchemaDriftError("KRIC dataset 941 XLSX", {"location": ("상세위치",)}, ())
    await world.collect()
    del world.files[TOILET]
    monkeypatch.setattr(rail_amenity_collection, "PARSER_REVISION", 2)
    world.now += timedelta(hours=1)
    assert (await world.collect())["stored_file_count"] == 16
    assert TOILET in world.downloads


async def test_a_network_failure_is_retried_the_next_day_for_that_file_only(world):
    world.modified[TOILET] = KricNetworkError("KRIC dataset page request failed")
    result = await world.collect()
    assert (result["status"], result["stored_file_count"]) == ("partial", 15)
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert (saved.collected_at, saved.rejected_modified_on) == (None, None)
    del world.modified[TOILET]
    world.now += timedelta(days=1)
    assert (await world.collect())["status"] == "success" and world.pages == [TOILET]


async def test_a_rate_limit_stops_the_run(world):
    first = next(iter(STATION_AMENITY_DATASETS))
    world.modified[first] = KricRateLimitError("KRIC dataset page request rate limited: HTTP 429")
    assert (await world.collect())["status"] == "failed" and world.pages == [first]


async def test_unlinked_stations_are_stored_counted_and_reported_when_they_jump(world):
    known = [("공항철도", "공항철도선", "서울역")] * 20
    world.files[TOILET] = [*known, ("공항철도", "공항철도선", "DMC")]
    result = await world.collect()
    assert (result["status"], result["files"]["toilet"]["unlinked"]) == ("success", 1)
    [unlinked] = await world.rows(RailAmenityStation, dataset_id=TOILET, identity_key=None)
    assert unlinked.station_name == "DMC"

    world.now += timedelta(days=30)
    world.modified[TOILET] = date(2027, 1, 20)
    world.files[TOILET] = [*known, *(("새운영사", "공항철도선", f"역{index}") for index in range(12))]
    result = await world.collect()
    assert (result["status"], result["unlinked_increased"]) == ("partial", "toilet")
    # 자료는 게시한다. 다음 실행은 다시 부르지 않는다.
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert (saved.outcome, saved.unlinked_count) == ("stored", 12)
    [run] = [row for row in await world.rows(CollectionRun) if row.status == "partial"]
    assert "toilet" in run.error_message


async def test_a_new_station_is_linked_without_downloading(world):
    world.files[TOILET] = [("공항철도", "공항철도선", "새역")] * 5
    await world.collect()
    async with world.factory() as session:
        place = RailStationReference(source="kric_public_file", identity_key="공항철도|공항철도선|새역", station_name="새역",
                                     operating_line_name="공항철도선", rail_operator_name="공항철도", first_seen_at=START, last_seen_at=START)
        session.add(place)
        await session.flush()
        head = await session.get(ReferenceExportState, ("rail-station", "nationwide"))
        head.member_ids = [*head.member_ids, place.id]
        await session.commit()
    world.now += timedelta(days=1)
    result = await world.collect()
    assert (result["status"], result["relinked_station_count"], world.pages) == ("skipped", 1, [])
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert saved.unlinked_count == 0


async def test_disabled_collection_does_nothing(world):
    world.settings = world.settings.model_copy(update={"rail_reference_collection_enabled": False})
    assert (await world.collect())["status"] == "skipped" and world.pages == []


async def test_receipts_do_not_hold_the_file(world):
    await world.collect()
    receipts = await world.rows(RawApiResponse, source="kric_station_amenities")
    assert len(receipts) == 16 and all(len(row.body_text) < 500 and "kric/" in row.body_text for row in receipts)
