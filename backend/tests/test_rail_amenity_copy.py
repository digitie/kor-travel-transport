"""편의시설 파일의 사본: 남기는 번호, 빼는 시설, 임시 파일. 이름과 번호는 모두 지어낸 것이다."""
from __future__ import annotations

from datetime import date
from io import BytesIO
import tempfile

from kric import KricServerError, StationAmenity, StationAmenityFile, parse_station_amenity_xlsx
from openpyxl import Workbook
import pytest

from app.services.rail_amenity_copy import ITEM_FIELDS, build_copy, office_phone_numbers, read_copy


@pytest.mark.parametrize(("value", "expected"), [
    ("02-000-0000", "02-000-0000"), ("(02)000-0000", "02-000-0000"), ("031)0000-0000", "031-0000-0000"), ("0510000000", "051-000-0000"),
    ("1588-0000", "1588-0000"), ("070-0000-0000", "070-0000-0000"), ("02-000-0000\n(점검 : 1588-0000)", "02-000-0000, 1588-0000"),
    ("031-000-0000/031-000-0001", "031-000-0000, 031-000-0001"), ("02-000-0000, 02-000-0000", "02-000-0000"),
    ("200000000", "02-0000-0000"), ("310000000", "031-000-0000"),  # 엑셀이 앞의 0을 지운 번호
    ("051-000-0000~4", "051-000-0000"),
    # 휴대전화, 지역번호가 없는 번호, 이름, 자릿수가 모자란 번호는 버린다.
    ("010-0000-0000", None), ("1000000000", None), ("010 0000 0000", None), ("016-000-0000", None), ("2000-0000", None),
    ("홍길동", None), ("1588-00", None), ("02-000-0000(홍길동 010-0000-0000)", "02-000-0000"),
])
def test_only_office_numbers_are_kept(value, expected):
    assert office_phone_numbers(value) == expected


def _file(*rows):
    return StationAmenityFile(dataset_id=941, amenity_code="toilet", amenity_name="화장실", worksheet_title="자료", rows=tuple(
        StationAmenity(dataset_id=941, amenity_code="toilet", operator_name="운영사", line_name="1호선", station_name="역", **row) for row in rows))


def _copy(*rows):
    return read_copy(build_copy(_file(*rows), content=b"original", modified_on=date(2026, 4, 9)))


@pytest.mark.parametrize(("note", "removed"), [
    ("삭제", True), ("폐쇄(삭제요청)", True), ("철거", True), ("00년0월 철거", True), ("철거 진행 중", True), ("현재 운영중단 상태", True),
    ("운영중지\n삭제요청", True),
    ("고장철거예정", False), ("기존 설비 철거 후 재설치", False), ("월중순까지 운영 일시 중단", False), ("일시 운영중단", False),
    ("운행중지(00.00.00~)", False), ("*중형 삭제됨", False), ("", False), (None, False),
])
def test_facilities_noted_as_gone_are_removed_and_counted(note, removed):
    copy = _copy({"location": "대합실", "note": note})
    assert (len(copy["rows"]), copy["removed_facility_count"], copy["source"]["row_count"]) == (0 if removed else 1, int(removed), 1)


def test_the_note_never_leaves_and_a_text_with_a_mobile_number_is_dropped():
    copy = _copy({"location": "역무실 010-0000-0000", "operating_hours": "09:00~18:00", "note": "담당 홍길동"})
    assert "note" not in ITEM_FIELDS and copy["rows"][0]["item"] == {"operating_hours": "09:00~18:00", "reference_date": None}


@pytest.mark.parametrize("broken", [False, True])
def test_reading_the_original_leaves_no_file(tmp_path, monkeypatch, broken):
    book = Workbook()
    book.active.append(["철도운영기관명", "운영기관코드", "운영노선명", "노선코드", "역명", "역 코드", "관리번호", "지상/지하 구분", "역층",
                        "게이트 내외 구분", "(근접) 출입구번호", "상세위치", "화장실 구분", "데이터 기준일자", "참고사항"])
    book.active.append(["운영사", "A", "1호선", "1", "역", "1", 1, "지하", "1", "내부", 1, "대합실", "공용", 20251231, "담당 홍길동"])
    stream = BytesIO()
    book.save(stream)
    content = stream.getvalue()[: 400 if broken else None]
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    if broken:
        with pytest.raises(KricServerError):
            parse_station_amenity_xlsx(content, dataset_id=941)
    else:
        copy = build_copy(parse_station_amenity_xlsx(content, dataset_id=941), content=content, modified_on=date(2026, 4, 9))
        assert "홍길동" not in copy.decode() and len(read_copy(copy)["rows"]) == 1
    assert list(tmp_path.iterdir()) == []
