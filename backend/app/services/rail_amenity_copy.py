"""편의시설 파일에서 개인 정보와 없어진 시설을 뺀 사본. 게시와 보관은 이 사본으로만 한다.

참고사항에는 담당자 이름과 휴대전화가, 전화번호 칸에는 휴대전화와 이름이 섞여 있다. 원본은 어디에도 저장하지 않고 sha256, 크기, 수정일만
사본에 적는다. 참고사항은 없어진 시설을 가리는 데만 쓰고 버린다.
"""
from __future__ import annotations

from datetime import date
import hashlib
import json
import re
from typing import Any
import unicodedata

from kric import StationAmenity, StationAmenityFile

#: 시설 항목으로 남기는 값. 원문 문자열이고 없으면 싣지 않는다. 전화번호만 기관 번호로 정리한다.
ITEM_FIELDS = (
    "facility_name", "kind", "ground", "floor", "exit_number", "location", "end_ground", "end_floor", "end_location", "direction",
    "gate", "quantity", "capacity", "operating_hours", "fee", "phone_number", "operation_status",
)
#: 참고사항이 이렇게 끝나는 시설은 없어졌거나 쓰지 않는다. `일시 중단`, `고장철거예정`처럼 아직 있는 시설은 남긴다.
_GONE = re.compile(r"(?:삭제(?:요청)?\)?|(?<!일시)(?<!일시 )(?:철거(?:\s*진행\s*중)?|운영\s*중[지단](?:\s*상태)?))$")
#: 휴대전화. 넓게 찾는다. 숫자 사이의 글자가 무엇이든 세 개까지는 구분자로 보고, 국가 번호와 엑셀이 앞의 0을 지운 것도 찾는다.
_MOBILE = re.compile(r"(?<!\d)(?:82\D{0,3})?0?1[016789]\D{0,3}\d{3,4}\D{0,3}\d{4}(?!\d)")
#: 기관 번호: 지역번호·070·080·050x와 15xx~19xx 대표번호. 지역번호가 없는 번호는 어느 기관인지 확인되지 않아 버린다.
_OFFICE = re.compile(
    r"(?<!\d)(0(?:2|[3-6][1-5]|[78]0|50\d))[-. )]*(\d{3,4})[-. ]*(\d{4})(?!\d)|(?<![\d-])(1[5-9]\d\d)[-. ]*(\d{4})(?!\d)")
#: 붙임표로 쓰인 다른 줄표.
_DASHES = re.compile("[\u2010-\u2015\u2212]")
#: 엑셀이 앞의 0을 지운 지역번호.
_LOST_ZERO = re.compile(r"(?:2|[3-6][1-5]|[78]0)\d{7,8}")


def _plain(value: str) -> str:
    """전각 숫자와 여러 줄표를 보통 글자로 바꾼다. 번호를 찾을 때만 쓰고 저장하는 값은 원문이다."""
    return _DASHES.sub("-", unicodedata.normalize("NFKC", value))


def _has_mobile(*values: str | None) -> bool:
    return any(value is not None and _MOBILE.search(_plain(value)) for value in values)


def office_phone_numbers(value: str) -> str | None:
    """기관 번호만 `02-123-4567` 꼴로 남긴다. 여러 개면 쉼표로 잇고 하나도 없으면 None이다.

    휴대전화가 하나라도 보이면 칸을 통째로 비운다. 그 뒤 여덟 자리가 `1588-0000` 같은 대표번호로 읽혀 남는 일을 막는다.
    """
    if _has_mobile(value):
        return None
    text = _plain(value)
    if _LOST_ZERO.fullmatch(text.strip()):
        text = "0" + text.strip()
    numbers = ("-".join(filter(None, match.groups())) for match in _OFFICE.finditer(text))
    return ", ".join(dict.fromkeys(numbers)) or None


def _item(row: StationAmenity) -> dict[str, Any]:
    item: dict[str, Any] = {}
    for name in ITEM_FIELDS:
        value = getattr(row, name)
        if value is not None and name == "phone_number":
            value = office_phone_numbers(value)
        if value is not None and not _has_mobile(value):
            item[name] = value
    return {**item, "reference_date": row.reference_date.isoformat() if row.reference_date else None}


def build_copy(parsed: StationAmenityFile, *, content: bytes, modified_on: date) -> bytes:
    # 역을 가리키는 칸에 휴대전화가 있는 행은 그 칸만 비울 수 없어 통째로 뺀다.
    kept = [row for row in parsed.rows if not _GONE.search((row.note or "").strip())
            and not _has_mobile(row.operator_name, row.line_name, row.station_name)]
    return json.dumps({
        "dataset_id": parsed.dataset_id, "amenity_code": parsed.amenity_code,
        "source": {"sha256": hashlib.sha256(content).hexdigest(), "byte_size": len(content), "modified_on": modified_on.isoformat(),
                   "row_count": len(parsed.rows)},
        "removed_facility_count": len(parsed.rows) - len(kept),
        "rows": [{"operator_name": row.operator_name, "line_name": row.line_name, "station_name": row.station_name, "item": _item(row)}
                 for row in kept],
    }, ensure_ascii=False, sort_keys=True).encode()


def read_copy(content: bytes) -> dict[str, Any]:
    copy: dict[str, Any] = json.loads(content)
    return copy
