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
#: 숫자 사이의 구분자. 기호와 빈칸은 몇 개든, 글자가 끼면 괄호 하나(`(직통)`)나 세 글자까지 본다.
_SEP = r"(?:[\W_]*|\D{0,3}|[\W_]*[(\[][^()\[\]\d]{0,20}[)\]][\W_]*)"
#: 휴대전화. 010이나 국가 번호로 시작하면 넓게 찾는다. 뒤 숫자를 어떻게 끊어 적었든 기호로만 나뉘어 있으면 한 번호로 본다.
_MOBILE = re.compile(rf"(?<!\d)(?:0*82{_SEP}(?:0{_SEP})?1|0\)?\s*1|0\s+1\s+)[016789](?:{_SEP}\d{{3,4}}{_SEP}\d{{4}}|(?:[\W_]*\d){{7}})")
#: 엑셀이 앞의 0을 지운 휴대전화. `10분 500원 1000원` 같은 글과 섞이지 않게 010 번호의 자릿수이거나 붙임표로만 이은 것만 찾는다.
_LOST_ZERO_MOBILE = re.compile(r"(?<!\d)(?:10(?:[^\w,]|_)*\d{4}(?:[^\w,]|_)*\d{4}|1[016789]-?\d{3,4}-?\d{4})(?!\d)")
#: 전화번호 칸에서만 쓴다. 10이나 016 뒤의 여덟 자리가 대표번호로 읽혀 남지 않게 한다.
_SPLIT_MOBILE = re.compile(rf"(?<!\d)1[016789](?!\d){_SEP}\d{{3,4}}{_SEP}\d{{4}}(?!\d)")
#: 기관 번호: 지역번호·070·080·050x와 15xx~19xx 대표번호. 지역번호가 없는 번호는 어느 기관인지 확인되지 않아 버린다.
_OFFICE = re.compile(
    r"(?<!\d)(0(?:2|[3-6][1-5]|[78]0|50\d))[-. )]*(\d{3,4})[-. ]*(\d{4})(?!\d)|(?<![\d-])(1[5-9]\d\d)[-. ]*(\d{4})(?!\d)")
#: 붙임표로 쓰인 다른 줄표.
_DASHES = re.compile("[\u2010-\u2015\u2212]")
#: 보이지 않는 글자(폭 없는 빈칸, 숫자를 감싸는 네모 등). 숫자 사이에 끼어 있어도 번호를 찾는다.
_INVISIBLE = frozenset({"Cf", "Mn", "Me"})
#: 엑셀이 앞의 0을 지운 지역번호.
_LOST_ZERO = re.compile(r"(?:2|[3-6][1-5]|[78]0)\d{7,8}")


def _plain(value: str) -> str:
    """전각 숫자와 여러 줄표를 보통 글자로 바꾼다. 번호를 찾을 때만 쓰고 저장하는 값은 원문이다."""
    text = _DASHES.sub("-", unicodedata.normalize("NFKC", value))
    return "".join(char for char in text if unicodedata.category(char) not in _INVISIBLE)


def _readings(value: str) -> tuple[str, str]:
    """번호를 찾을 두 가지 읽기. 원문자와 위 첨자는 번호의 숫자일 수도, 번호 앞에 붙은 순번이나 각주일 수도 있다."""
    return _plain(value), _plain("".join(" " if unicodedata.category(char) == "No" else char for char in value))


def _has_mobile(*values: str | None) -> bool:
    return any(pattern.search(text) for value in values if value is not None for text in _readings(value)
               for pattern in (_MOBILE, _LOST_ZERO_MOBILE))


def office_phone_numbers(value: str) -> str | None:
    """기관 번호만 `02-123-4567` 꼴로 남긴다. 여러 개면 쉼표로 잇고 하나도 없으면 None이다.

    휴대전화가 하나라도 보이면 칸을 통째로 비운다. 그 뒤 여덟 자리가 `1588-0000` 같은 대표번호로 읽혀 남는 일을 막는다.
    """
    if _has_mobile(value) or any(_SPLIT_MOBILE.search(text) for text in _readings(value)):
        return None
    text = _readings(value)[1]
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
