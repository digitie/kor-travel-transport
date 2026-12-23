"""역사 편의시설 파일 수집: 이름 연결, 6개월 확인, 게시하지 않는 조건, 보관하는 사본, 못 이은 역 수."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
import hashlib
from io import BytesIO
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from kric import (
    STATION_AMENITY_DATASETS, KricFileDatasetInfo, KricNetworkError, KricRateLimitError, KricSchemaDriftError, StationAmenity,
    StationAmenityFile, parse_station_amenity_xlsx,
)
from openpyxl import Workbook
from sqlalchemy import select

from app.db.session import create_engine_and_session_factory, init_database
from app.models import CollectionRun, RailAmenityFile, RailAmenityStation, RailStationReference, RawApiResponse, ReferenceExportState
from app.services import rail_amenity_collection
from app.services.rail_amenity_collection import RailAmenityCollectionService
from app.services.rail_amenity_copy import read_copy
from app.services.rail_amenity_names import amenity_station_key, unique_station_keys

START = datetime(2027, 1, 1, 19, 20, tzinfo=UTC)
TOILET = 941
ORIGINAL = "담당 홍길동 010-0000-0000".encode()  # 원본에만 있어야 하는 값(지어낸 것)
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
        self.objects: dict[str, bytes] = {}
        self.store_error: Exception | None = None
        #: 행 번호 → 그 행에 더 적을 값.
        self.extra: dict[int, dict[str, str]] = {}
        self.other_sheets: int | None = 0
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

    async def download_dataset(self, *, dataset_id):
        self.downloads.append(dataset_id)
        return SimpleNamespace(dataset_id=dataset_id, content=ORIGINAL)

    @staticmethod
    def prefixed_key(*parts):
        return "/".join(parts)

    async def put_bytes(self, *, object_key, body, content_type):
        if self.store_error:
            raise self.store_error
        assert content_type == "application/json"
        self.objects[object_key] = body
        return SimpleNamespace(object_key=object_key)

    def parse_station_amenities(self, download):
        rows = self.files.get(download.dataset_id, [("공항철도", "공항철도선", "서울역")] * 5)
        if isinstance(rows, Exception):
            raise rows
        dataset = STATION_AMENITY_DATASETS[download.dataset_id]
        return StationAmenityFile(
            dataset_id=dataset.dataset_id, amenity_code=dataset.code, amenity_name=dataset.name, worksheet_title="자료",
            rows=tuple(StationAmenity(
                dataset_id=dataset.dataset_id, amenity_code=dataset.code, operator_name=operator, line_name=line,
                station_name=name, location=f"위치{index}", reference_date=date(2025, 12, 31 - index) if index < 3 else None,
                **self.extra.get(index, {}))
                for index, (operator, line, name) in enumerate(rows)), rows_only_in_other_sheets=self.other_sheets)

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


async def test_first_run_stores_every_file_and_the_next_round_downloads_only_changed_ones(world):
    result = await world.collect()
    assert (result["status"], result["stored_file_count"]) == ("success", 16)
    assert sorted(world.pages) == sorted(world.downloads) == sorted(STATION_AMENITY_DATASETS)
    [station] = await world.rows(RailAmenityStation, dataset_id=TOILET)
    assert (station.identity_key, station.reference_date) == ("공항철도|공항철도선|서울역", date(2025, 12, 29))
    assert station.items_json[0] == {"location": "위치0", "reference_date": "2025-12-31"}
    assert station.items_json[4]["reference_date"] is None

    # 이번 기간에 받은 파일은 기간이 끝날 때까지 다시 보지 않는다.
    world.now += timedelta(days=1)
    assert (await world.collect())["status"] == "skipped" and world.pages == []

    world.now += timedelta(days=180)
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
async def test_a_broken_file_keeps_the_old_data_and_fails_every_day_without_another_download(world, broken, error):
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

    # 다음 날에는 수정일만 보고 같은 이유로 다시 실패한다. "할 일 없음"으로 성공하면 반년 동안 아무도 모른다.
    world.now += timedelta(days=1)
    result = await world.collect()
    assert (result["status"], len(world.pages), world.downloads) == ("partial", 16, [])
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


async def test_the_window_is_checked_every_day_until_a_new_file_arrives(world):
    """배포하며 12월에 손으로 받아도 1월 기간을 건너뛰지 않고, 포털이 기간 중간에 올린 파일도 받는다."""
    world.now = datetime(2026, 12, 23, 3, tzinfo=UTC)
    assert (await world.collect())["stored_file_count"] == 16
    for day in (2, 3):
        world.now = datetime(2027, 1, day - 1, 19, 20, tzinfo=UTC)
        result = await world.collect()
        assert (result["status"], len(world.pages), world.downloads) == ("success", 16, [])
    world.modified[TOILET] = date(2027, 1, 3)
    world.now += timedelta(days=1)
    await world.collect()
    assert (len(world.pages), world.downloads) == (16, [TOILET])
    # 같은 날 다시 돌리면 부르지 않고, 다음 날부터 새로 받은 파일은 빼고 본다.
    world.now += timedelta(hours=1)
    assert (await world.collect())["status"] == "skipped"
    world.now += timedelta(hours=23)
    await world.collect()
    assert TOILET not in world.pages and len(world.pages) == 15


@pytest.mark.parametrize(("local", "inside"), [
    ((2027, 1, 1, 23), False), ((2027, 1, 2, 0), True), ((2027, 1, 8, 23), True), ((2027, 1, 9, 0), False), ((2027, 7, 2, 4), True),
    ((2027, 2, 2, 4), False),
])
def test_the_window_is_the_first_week_of_january_and_july_in_korea(local, inside):
    now = datetime(*local, tzinfo=ZoneInfo("Asia/Seoul"))
    start = rail_amenity_collection.window_start(now.astimezone(UTC))
    assert start == (datetime(local[0], local[1], 2, tzinfo=ZoneInfo("Asia/Seoul")) if inside else None)


async def test_a_new_parser_reads_the_file_again_even_after_a_network_failure(world, monkeypatch):
    await world.collect()
    monkeypatch.setattr(rail_amenity_collection, "PARSER_REVISION", 2)
    world.modified[TOILET] = KricNetworkError("KRIC dataset page request failed")
    world.now += timedelta(days=1)
    assert (await world.collect())["stored_file_count"] == 15
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert saved.parser_revision == 1
    del world.modified[TOILET]
    world.now += timedelta(days=1)
    await world.collect()
    [saved] = await world.rows(RailAmenityFile, dataset_id=TOILET)
    assert (world.downloads, saved.parser_revision) == ([TOILET], 2)


async def test_unknown_headers_are_counted_not_named(world):
    world.files[TOILET] = KricSchemaDriftError("KRIC dataset 941 XLSX", {"location": ("상세위치",)}, ("홍길동 010-0000-0000", "대합실"))
    await world.collect()
    texts = [row.parse_error for row in await world.rows(RawApiResponse, parse_status="schema_drift")]
    texts += [row.error_message for row in await world.rows(CollectionRun)]
    assert "상세위치" in texts[0] and "2개" in texts[0] and not any("홍길동" in text or "대합실" in text for text in texts)


async def test_unknown_headers_do_not_reach_the_library_warning_either(world, monkeypatch, caplog):
    # 제목 줄의 한 칸에 자료 값이 들어온 파일을 실제 해석기로 읽는다.
    book = Workbook()
    book.active.append(["철도운영기관명", "운영기관코드", "운영노선명", "노선코드", "역명", "역 코드", "관리번호", "지상/지하 구분", "역층",
                        "게이트 내외 구분", "(근접) 출입구번호", "홍길동 010-0000-0000", "화장실 구분", "데이터 기준일자", "참고사항"])
    book.active.append(["운영사", "A", "1호선", "1", "역", "1", 1, "지하", "1", "내부", 1, "대합실", "공용", 20251231, None])
    stream = BytesIO()
    book.save(stream)
    fake = world.parse_station_amenities
    monkeypatch.setattr(world, "parse_station_amenities", lambda download: fake(download) if download.dataset_id != TOILET
                        else parse_station_amenity_xlsx(stream.getvalue(), dataset_id=TOILET), raising=False)
    with caplog.at_level("DEBUG"):
        await world.collect()
    warnings = [record.getMessage() for record in caplog.records if record.name == "kric"]
    assert len(warnings) == 1 and "상세위치" in warnings[0] and "1개" in warnings[0]
    assert "홍길동" not in caplog.text and "0000" not in caplog.text
    # API 응답의 필드 이름은 자료 값이 아니라서 그대로 남긴다.
    caplog.clear()
    logging.getLogger("kric").warning("%s", KricSchemaDriftError("trainUseInfo/x", {"name": ("stinNm",)}, ("newField",)))
    assert "newField" in caplog.text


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
    # 역 파일을 새로 받아 역 키가 바뀌면 그 수집이 끝날 때 다시 잇는다. 포털은 부르지 않는다.
    world.pages = []
    async with world.factory() as session:
        place = await session.scalar(select(RailStationReference).where(RailStationReference.station_name == "새역"))
        place.identity_key = "공항철도|공항철도선|새 키"
        await session.commit()
        assert await rail_amenity_collection.relink_amenity_stations(session) == 1
    [station] = await world.rows(RailAmenityStation, dataset_id=TOILET)
    assert (station.identity_key, world.pages) == ("공항철도|공항철도선|새 키", [])


async def test_disabled_collection_does_nothing(world):
    world.settings = world.settings.model_copy(update={"rail_reference_collection_enabled": False})
    assert (await world.collect())["status"] == "skipped" and world.pages == []


async def test_receipts_do_not_hold_the_file(world):
    await world.collect()
    receipts = await world.rows(RawApiResponse, source="kric_station_amenities")
    assert len(receipts) == 16 and all(len(row.body_text) < 500 and "kric/" in row.body_text for row in receipts)


async def test_the_copy_is_stored_instead_of_the_original_and_gives_the_same_stations(world):
    world.extra = {0: {"note": "담당 홍길동 010-0000-0000", "phone_number": "010-0000-0000"},
                   1: {"note": "폐쇄(삭제요청)"}, 2: {"phone_number": "(02)000-0000"}, 3: {"phone_number": "02-000-0000 / 010-0000-0000"}}
    result = await world.collect()
    assert result["files"]["toilet"]["rows"] == 5 and result["files"]["toilet"]["removed_facilities"] == 1
    [key] = [key for key in world.objects if f"/{TOILET}/" in key]
    source = {"sha256": hashlib.sha256(ORIGINAL).hexdigest(), "byte_size": len(ORIGINAL), "modified_on": "2026-04-09", "row_count": 5}
    copy = read_copy(world.objects[key])
    assert key == f"kric/station-amenities/{TOILET}/{source['sha256']}-r1.json" and copy["source"] == source
    [station] = await world.rows(RailAmenityStation, dataset_id=TOILET)
    assert [(item["location"], item.get("phone_number")) for item in station.items_json] == [
        ("위치0", None), ("위치2", "02-000-0000"), ("위치3", None), ("위치4", None)]
    receipts = await world.rows(RawApiResponse, source="kric_station_amenities")
    everything = "".join(body.decode() for body in world.objects.values()) + str([row.items_json for row in await world.rows(
        RailAmenityStation)]) + str([(row.body_text, row.parse_error) for row in receipts])
    assert "홍길동" not in everything and "010-0000" not in everything and "삭제요청" not in everything

    # 보관한 사본을 다시 게시해도 같은 자료가 된다.
    before = [(row.station_name, row.identity_key, row.reference_date, row.items_json) for row in await world.rows(RailAmenityStation, dataset_id=TOILET)]
    async with world.factory() as session:
        file = await session.get(RailAmenityFile, TOILET)
        await RailAmenityCollectionService(world.settings)._publish(session, file, copy, file.modified_on)
        await session.commit()
    after = [(row.station_name, row.identity_key, row.reference_date, row.items_json) for row in await world.rows(RailAmenityStation, dataset_id=TOILET)]
    assert after == before


async def test_a_file_that_cannot_be_stored_is_not_published(world):
    world.store_error = KricNetworkError("storage is not reachable")
    result = await world.collect()
    assert (result["status"], result["error_file_count"], world.objects) == ("failed", 16, {})
    assert await world.rows(RailAmenityStation) == []
    world.store_error = None
    world.now += timedelta(days=1)
    assert (await world.collect())["stored_file_count"] == 16


@pytest.mark.parametrize("rows", [0, 1, None])
async def test_unread_later_sheets_are_reported_as_unknown_not_zero(world, rows):
    world.other_sheets = rows
    assert (await world.collect())["files"]["toilet"]["rows_only_in_other_sheets"] == rows
    receipt = (await world.rows(RawApiResponse, source="kric_station_amenities"))[0]
    assert json.loads(receipt.body_text)["rows_only_in_other_sheets"] == rows


async def test_a_rejected_file_leaves_no_copy(world):
    world.files[TOILET] = []
    await world.collect()
    assert len(world.objects) == 15 and not any(f"/{TOILET}/" in key for key in world.objects)
