"""KRIC 노선 순서에서 순번이 이어지는 두 역이 실제 이웃인지 저장된 자료로 확인한다.

원천은 지선·순환·끊긴 구간을 한 순번 목록에 섞어 주므로 순번만으로는 이웃이 아니다. 같은 열차가 두 역에 연달아 서는 것이
근거다. 열차번호나 시간표가 없는 노선은 사람이 순서를 확인한 역 목록과 똑같을 때만 인정한다.
규칙은 docs/service-rail-station-detail.md의 "역 상세"를 따른다.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from hashlib import sha256
from typing import Any

#: 한 열차의 운행: (요일, 열차번호, 시발역, 종착역). 번호를 나눠 쓰는 다른 운행을 한 열차로 잇지 않는다.
Train = tuple[str, str, str | None, str | None]
#: 두 역에 모두 서지만 연달아 서지 않는 열차가 연달아 서는 열차의 이 비율을 넘으면 이웃이 아니다. 0이 아닌 이유는 원천에 한 역의
#: 시각만 어긋난 열차가 있어서다(2026-12-22 5호선 5056 등, 약 720편에 1~2편).
MAX_CONFLICT_RATIO = 0.01
#: 연달아 서는 열차가 두 역 중 열차가 적은 쪽의 이 비율에 못 미치면 이웃이 아니다. 끊긴 두 구간에서 열차번호 몇 개가 우연히 겹친
#: 것을 거른다. 급행이 지나치는 역은 열차가 적은 쪽이라 비율이 낮아지지 않는다(2026-12-22 확인된 구간의 최솟값 0.994).
MIN_DIRECT_RATIO = 0.5
#: 순번이 이어지지만 이웃이 아닌 두 역: (권역, 노선, (운영기관, 역 코드) 둘). 6호선 구산과 새절 사이에는 응암이 있는데, 응암의
#: 시간표가 빠지면 열차가 두 역에 연달아 서는 것으로 보인다.
NOT_ADJACENT = frozenset({("01", "6", frozenset({("S1", "2616"), ("S1", "2617")}))})
#: 시간표에 열차번호가 없거나(부산 1~4호선) 시간표가 없는(신분당선) 노선에서 순서를 직접 확인한 역 목록의 지문.
#: 부산은 저장된 출발 시각이 모든 구간에서 일정하게 밀리는 것으로, 신분당선은 공개 역 순서로 확인했다(2026-12-22).
REVIEWED_ROUTES: dict[tuple[str, str], str] = {
    ("01", "D1"): "baebefb54ecdb0f70c7287b41e796a4f01c71c5d265b850a681a34880ebe17ba",
    ("02", "1"): "f1cebc8512bac89d98c1c09b6aef15ed40328ebb9bfba0c3393b645c4a70ed4e",
    ("02", "2"): "bca05f235fe2438135241f4459cd33271999645af72fb170176f0a2ce8c7760e",
    ("02", "3"): "c94ee21dfc48b4f10df3605c316f5675ea2f6ca4879a79fd1f918223b771646d",
    ("02", "4"): "dad34eb4465acba0d50ae4f4ee4bc71ac363aeda2467aa803c1e6661e83a2e98",
}

#: 시간표가 없는 지선 역의 실제 이웃: (권역, 노선) → (확인할 때의 역 목록 지문, 지선마다 갈라지는 본선 역부터 차례로 적은 역 코드).
#: 2호선 성수지선(성수-용답-신답-용두-신설동)과 신정지선(신도림-도림천-양천구청-신정네거리-까치산). 2026-12-23에 세 공식 자료에서 순서가
#: 같음을 확인했다: 서울교통공사 사이버 노선도, 서울교통공사 역간거리 파일(서울 열린데이터광장 OA-12034, 2024-08-10), 서울시 지하철 노선도(2023-12).
REVIEWED_BRANCHES: dict[tuple[str, str], tuple[str, tuple[tuple[str, ...], ...]]] = {
    ("01", "2"): ("e83ae05bb990e300bc3948ea1c7ad1d9514e19b4b9699987ac7f1544fe7ffb47",
                  (("211", "244", "245", "250", "246"), ("234", "247", "248", "249", "234-4"))),
}


def same_station(stop: Mapping[str, Any], operator: str, code: str, name: str | None) -> bool:
    """같은 원천의 두 자료가 앞자리 0만 다르게 적은 역 코드(부산 `0119`·`119`)는 역 이름까지 같을 때만 같은 역이다."""
    if stop["operator_code"] != operator:
        return False
    return stop["station_code"] == code or (
        stop["station_code"].lstrip("0") == code.lstrip("0") and stop["station_name"] == name)


def match_stations(
    stops: Sequence[Mapping[str, Any]], stations: Sequence[Sequence[Any]],
) -> list[set[int]]:
    """한 노선의 정차역마다 맞는 역의 자리(`stations`의 순서)를 찾는다. `stations`는 (운영기관, 역 코드, 역 이름)이다.

    역 코드로 찾는다. 노선 자료와 역 코드 파일의 코드가 다르면(신분당선 `D016`·`4316`, 부산 `0095`·`195`) 같은 운영기관에서 코드로
    이어지지 않은 것끼리 이름을 비교하고, 양쪽에 하나씩일 때만 잇는다.
    """
    matched = [{number for number, identity in enumerate(stations) if same_station(stop, *identity)} for stop in stops]
    used = set().union(*matched)
    codes: dict[tuple[str, str], set[str]] = defaultdict(set)
    for stop, numbers in zip(stops, matched, strict=True):
        if not numbers and stop["station_name"]:
            codes[(stop["operator_code"], stop["station_name"])].add(stop["station_code"])
    names: dict[tuple[str, str], set[int]] = defaultdict(set)
    for number, (operator, _, name) in enumerate(stations):
        if number not in used and name:
            names[(operator, name)].add(number)
    for stop, numbers in zip(stops, matched, strict=True):
        key = stop["operator_code"], stop["station_name"]
        if not numbers and len(codes.get(key, ())) == 1 and len(names.get(key, ())) == 1:
            numbers |= names[key]
    return matched


def route_fingerprint(stops: Iterable[Mapping[str, Any]]) -> str:
    rows = sorted([stop["route_code"], stop["sequence"], stop["operator_code"], stop["station_code"], stop["station_name"]]
                  for stop in stops)
    return sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def outdated_reviews(route: tuple[str, str], stops: Iterable[Mapping[str, Any]]) -> bool:
    """사람이 확인한 뒤 역 목록이 바뀐 노선인가. 그 노선은 다시 확인할 때까지 고정 목록을 쓰지 않는다."""
    reviewed = {REVIEWED_ROUTES.get(route), REVIEWED_BRANCHES.get(route, (None,))[0]} - {None}
    return bool(reviewed) and route_fingerprint(stops) not in reviewed


def clock_seconds(item: Mapping[str, Any]) -> int | None:
    """출발(종착역은 도착) 시각의 초. 새벽 3시 전은 전날 운행의 끝으로 본다."""
    text = str(item.get("departure_time") or item.get("arrival_time") or "").replace(":", "")
    if len(text) not in (4, 6) or not text.isascii() or not text.isdigit():
        return None
    seconds = int(text[:2]) * 3600 + int(text[2:4]) * 60 + int(text[4:] or 0)
    return seconds + 86400 if seconds < 3 * 3600 else seconds


class TrainStops:
    """한 노선의 열차별 정차 순서. 역은 `kric_station_codes.id`로 가린다."""

    def __init__(self) -> None:
        self.trains: dict[Train, set[tuple[int, int]]] = defaultdict(set)

    def add(self, station_id: int, day: str, items: Iterable[Mapping[str, Any]]) -> None:
        for item in items:
            seconds, number = clock_seconds(item), item.get("train_number")
            if seconds is not None and number:
                self.trains[(day, number, item.get("origin_station_code"), item.get("terminal_station_code"))].add(
                    (seconds, station_id))

    def neighbors(self) -> _Neighbors:
        serving: dict[int, set[int]] = defaultdict(set)
        steps: dict[frozenset[int], set[int]] = defaultdict(set)
        for number, calls in enumerate(self.trains.values()):
            order = sorted(calls)
            if len({seconds for seconds, _ in order}) < len(order):
                continue  # 같은 시각에 두 역에 서면 순서를 알 수 없다.
            for _, station in order:
                serving[station].add(number)
            for (_, first), (_, second) in zip(order, order[1:], strict=False):
                steps[frozenset((first, second))].add(number)
        return _Neighbors(serving, steps)


class _Neighbors:
    def __init__(self, serving: dict[int, set[int]], steps: dict[frozenset[int], set[int]]) -> None:
        self.serving, self.steps = serving, steps

    def confirmed(self, first: int, second: int) -> bool | None:
        """이웃이면 True, 연달아 서는 열차가 하나도 없으면 False. 있는데 비율에 못 미치면 어느 쪽도 아니므로 None이다."""
        direct = self.steps.get(frozenset((first, second)), set())
        if not direct:
            return False
        here, there = self.serving.get(first, set()), self.serving.get(second, set())
        return (len((here & there) - direct) <= len(direct) * MAX_CONFLICT_RATIO
                and len(direct) >= min(len(here), len(there)) * MIN_DIRECT_RATIO) or None


def _plain(name: str | None) -> str:
    return (name or "").split("(")[0].strip()


def verify_neighbors(
    route: tuple[str, str], stops: list[dict[str, Any]], stations: list[tuple[int, str, str, str]], trains: TrainStops,
) -> list[dict[str, Any]]:
    """각 역에 `next_verified`(바로 다음 순번의 역이 실제 이웃인가)를 적어 돌려준다.

    한쪽 순번에 역이 여럿이면 `next_verified`는 거짓이다. 대신 다음 순번의 역에서 이웃이 아닌 것을 뺀 나머지를 `next_links`에 적는다.
    `next_links[].verified`는 이웃임을 확인했으면 true, 근거가 없거나 모자라면 null이다. `stations`는 (역 id, 운영기관, 역 코드, 역 이름)이다.
    고정 목록의 지선이 끝나는 역에는 `branch_end`를 적는다. 그 역의 한쪽에는 이웃이 없다.
    시간표가 없는 역은 열차가 그냥 지나친 것처럼 보인다. 그 역과 순번의 앞뒤 역이 낀 구간은 확인하지 않고, 노선 목록에 없어 어디
    있는지 모르면 노선 전체를 확인하지 않는다.
    """
    fingerprint = route_fingerprint(stops)
    reviewed = REVIEWED_ROUTES.get(route) == fingerprint
    reviewed_print, chains = REVIEWED_BRANCHES.get(route, ("", ()))
    if reviewed_print != fingerprint:
        chains = ()
    branch_ends = {chain[-1] for chain in chains}
    branch_codes = {code for chain in chains for code in chain[1:]}
    branch_pairs = {frozenset(pair) for chain in chains for pair in zip(chain, chain[1:], strict=False)}
    neighbors = trains.neighbors()
    matched = match_stations(stops, [identity for _, *identity in stations])
    groups: dict[tuple[str, int], list[int]] = defaultdict(list)
    for index, stop in enumerate(stops):
        groups[(stop["route_code"], stop["sequence"])].append(index)

    def station_id(index: int) -> int | None:
        return stations[next(iter(matched[index]))][0] if len(matched[index]) == 1 else None

    unseen = {row_id for row_id, *_ in stations if not neighbors.serving.get(row_id)}
    located = {stations[number][0]: key for key, group in groups.items() for index in group
               for number in matched[index] if stations[number][0] in unseen}
    # 고정 목록의 지선 역은 자리를 알고 있어 본선의 두 역 사이에 끼지 않는다.
    known_place = {row_id for row_id, _, code, _ in stations if code in branch_codes}
    doubted = [key for row_id, key in located.items() if row_id not in known_place]
    doubtful = {(code, sequence + step) for code, sequence in doubted for step in (-1, 0, 1)}
    # 다른 역과 순번을 나눠 쓰는 역은 나란한 갈래에 있어 본선의 두 역 사이에 끼지 않는다. 갈림 구간에서는 순번에 홀로 있는 역만 본다.
    alone = {(code, sequence + step) for code, sequence in doubted if len(groups[(code, sequence)]) == 1
             for step in (-1, 0, 1)}

    def joined(index: int, step: int) -> bool:
        """바로 다음(1)이나 앞(-1) 순번에 열차로 확인된 이웃이 있는가."""
        mine, key = station_id(index), (stops[index]["route_code"], stops[index]["sequence"] + step)
        return mine is not None and any(
            other is not None and neighbors.confirmed(mine, other) for other in map(station_id, groups.get(key, ())))

    def adjacent(here: int, there: int, single: bool) -> bool | None:
        """바로 다음 순번의 역이 실제 이웃이면 True, 아니면 False, 근거가 없으면 None."""
        first, second = stops[here], stops[there]
        names = _plain(first["station_name"]), _plain(second["station_name"])
        if not all(names) or names[0] == names[1]:
            return False  # 운영기관 경계역은 같은 역이 두 순번으로 실릴 수 있다.
        pair = frozenset((item["operator_code"], item["station_code"]) for item in (first, second))
        if (*route, pair) in NOT_ADJACENT:
            return False
        if reviewed:
            return True if single else None
        keys = {(first["route_code"], first["sequence"] + step) for step in (0, 1)}
        if len(located) < len(unseen) or keys & (doubtful if single else alone):
            return None
        one, two = station_id(here), station_id(there)
        if one is None or two is None:
            return None
        codes = frozenset((first["station_code"], second["station_code"]))
        listed = codes in branch_pairs if codes & branch_codes else None
        if one in unseen or two in unseen:
            return listed
        confirmed = neighbors.confirmed(one, two)
        if listed is None:
            # 이웃이 아니라고 하려면 두 역 모두 그쪽의 다른 역과 이웃이어야 한다. 이웃이 하나도 없는 역은 시간표가 어긋난 것일 수 있다.
            return None if confirmed is False and not (joined(here, 1) and joined(there, -1)) else confirmed
        return confirmed if listed == confirmed else None  # 고정 목록과 시간표가 다르면 어느 쪽도 쓰지 않는다.

    result = []
    for index, stop in enumerate(stops):
        following = groups.get((stop["route_code"], stop["sequence"] + 1), [])
        single = len(groups[(stop["route_code"], stop["sequence"])]) == len(following) == 1
        verdicts = [(stops[there], adjacent(index, there, single)) for there in following]
        saved = {key: value for key, value in stop.items() if key not in ("next_links", "branch_end")}
        saved["next_verified"] = single and verdicts[0][1] is True
        if verdicts and not single:
            saved["next_links"] = [{"operator_code": other["operator_code"], "station_code": other["station_code"], "verified": verdict}
                                   for other, verdict in verdicts if verdict is not False]
        if stop["station_code"] in branch_ends:
            saved["branch_end"] = True
        result.append(saved)
    return result
