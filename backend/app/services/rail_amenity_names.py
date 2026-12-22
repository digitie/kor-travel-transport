"""역사 편의시설 파일의 역을 우리 철도역에 잇는 이름 규칙과 별칭.

파일의 역 코드는 KRIC Open API의 역 코드와 체계가 달라 쓰지 않는다(2026-12-22 파일 16개에서 일치 0건). 운영기관·노선·역명이 모두 같고
후보가 하나뿐일 때만 잇는다. 후보가 둘 이상이거나 없으면 비워 둔다. 별칭은 이 파일에만 두고 근거를 함께 적는다.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
import re
import unicodedata

StationName = tuple[str, str, str]

#: 같은 운영기관의 다른 표기(공백과 `(주)`를 뺀 이름). 왼쪽은 파일, 오른쪽은 우리 철도역 자료다. 근거: 2026-12-22 두 자료의 전체 이름 대조.
OPERATORS = {
    "한국철도공사": "코레일",
    "인천국제공항공사": "인천공항",
    "우이신설경전철": "우이신설도시철도",
    "대구도시철도": "대구교통공사",
    "서울시메트로9호선": "서울9호선",
    "남서울경전철": "신림선",
}
#: 한 노선의 다른 표기. (운영기관, 파일 노선명) → 우리 노선명.
LINES = {
    ("공항철도", "공항철도"): "공항철도선",
    ("의정부경전철", "의정부"): "의정부경전철",
    ("지티엑스에이운영", "GTX-A노선"): "GTX-A",
    # 진접선은 4호선의 연장 구간이고 남양주도시공사가 맡는 4호선 역은 이 구간뿐이다.
    ("남양주도시공사", "4호선"): "진접선",
    # 우리 자료에 세 이름이 섞여 있다(분당선 35역, 수인선 22역, 수인분당선 6역). 이름이 겹치는 안산은 후보가 둘이라 비워 둔다.
    ("코레일", "분당선"): "수인분당선",
    ("코레일", "수인선"): "수인분당선",
}
#: 한 노선을 두 회사가 나눠 맡고 자료마다 다르게 적은 노선. 9호선 언주~중앙보훈병원 13곳이 파일에는 서울9호선, 우리 자료에는
#: 서울교통공사다. 9호선 38곳은 역명이 모두 다르다(2026-12-23 확인, 시험으로 고정).
SHARED_LINES = {("서울교통공사", "9호선"): "서울9호선"}
#: 이름이 공식으로 바뀐 역. 옛 이름이 남은 파일만 새 이름으로 읽는다. 줄임말·표기 차이는 넣지 않는다.
RENAMED = {
    # 2024년 10월 변경: https://mediahub.seoul.go.kr/archives/2020093
    ("서울교통공사", "4호선", "당고개"): "불암산",
    # 서울시 지명위원회 결정: https://m.go.seoul.co.kr/news/2024/03/01/20240301500139
    ("서울교통공사", "7호선", "뚝섬유원지"): "자양",
    # 대구시 역명 변경 추진 발표: https://www.kbmaeil.com/article/202403170387755 (KRIC 역사정보 파일도 새 이름이다)
    ("대구교통공사", "2호선", "대공원"): "수성알파시티",
}


def _plain(value: str | None) -> str:
    # NFKC가 가운뎃점 `ㆍ`(U+318D)을 한글 자모로 바꾸므로 먼저 지운다.
    text = unicodedata.normalize("NFKC", re.sub(r"[·ㆍ∙・•.]", "", value or ""))
    return re.sub(r"\s", "", re.sub(r"\([^)]*\)?", "", text))


def _station(value: str | None) -> str:
    """괄호 속 부역명, 가운뎃점, 끝의 `역`을 뺀 이름. 두 글자 이름(`서역`)의 `역`은 이름의 일부로 본다."""
    name = _plain(value)
    return name[:-1] if name.endswith("역") and len(name) > 2 else name


def amenity_station_key(operator: str | None, line: str | None, station: str | None) -> StationName:
    operator_key = _plain(operator).removeprefix("주식회사").removesuffix("주식회사")
    operator_key = OPERATORS.get(operator_key, operator_key)
    line_key = _plain(line)
    line_key = LINES.get((operator_key, line_key), line_key)
    operator_key = SHARED_LINES.get((operator_key, line_key), operator_key)
    name = _station(station)
    return operator_key, line_key, RENAMED.get((operator_key, line_key, name), name)


def unique_station_keys(stations: Iterable[tuple[str, str | None, str | None, str | None]]) -> dict[StationName, str]:
    """(철도역 키, 운영기관, 노선, 역명) → 이름으로 하나만 가리키는 철도역. 이름이 겹치는 역은 뺀다."""
    found: dict[StationName, set[str]] = defaultdict(set)
    for identity_key, operator, line, name in stations:
        found[amenity_station_key(operator, line, name)].add(identity_key)
    return {key: keys.pop() for key, keys in found.items() if len(keys) == 1}
