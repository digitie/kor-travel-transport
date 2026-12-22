"""KRIC 노선 순서에서 순번이 이어지는 두 역이 실제 이웃인지 저장된 자료로 확인한다.

원천은 지선·순환·끊긴 구간을 한 순번 목록에 섞어 주므로 순번만으로는 이웃이 아니다. 같은 열차가 두 역에 연달아 서는 것이
근거다. 열차번호나 시간표가 없는 노선은 사람이 순서를 확인한 역 목록과 똑같을 때만 인정한다.
규칙은 docs/service-rail-station-detail.md의 "역 상세"를 따른다.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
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


def same_station(stop: Mapping[str, Any], operator: str, code: str, name: str | None) -> bool:
    """같은 원천의 두 자료가 앞자리 0만 다르게 적은 역 코드(부산 `0119`·`119`)는 역 이름까지 같을 때만 같은 역이다."""
    if stop["operator_code"] != operator:
        return False
    return stop["station_code"] == code or (
        stop["station_code"].lstrip("0") == code.lstrip("0") and stop["station_name"] == name)


def route_fingerprint(stops: Iterable[Mapping[str, Any]]) -> str:
    rows = sorted([stop["route_code"], stop["sequence"], stop["operator_code"], stop["station_code"], stop["station_name"]]
                  for stop in stops)
    return sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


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

    def confirmed(self, first: int, second: int) -> bool:
        direct = self.steps.get(frozenset((first, second)), set())
        here, there = self.serving.get(first, set()), self.serving.get(second, set())
        return (bool(direct) and len((here & there) - direct) <= len(direct) * MAX_CONFLICT_RATIO
                and len(direct) >= min(len(here), len(there)) * MIN_DIRECT_RATIO)


def _plain(name: str | None) -> str:
    return (name or "").split("(")[0].strip()


def verify_neighbors(
    route: tuple[str, str], stops: list[dict[str, Any]], stations: list[tuple[int, str, str, str]], trains: TrainStops,
) -> list[dict[str, Any]]:
    """각 역에 `next_verified`(바로 다음 순번의 역이 실제 이웃인가)를 적어 돌려준다.

    `stations`는 (역 id, 운영기관, 역 코드, 역 이름)이다. 한 순번에 역이 여럿이면 하나로 정할 수 없어 확인하지 않는다.
    시간표가 없는 역은 열차가 그냥 지나친 것처럼 보인다. 그 역과 순번의 앞뒤 역이 낀 구간은 확인하지 않고, 노선 목록에 없어 어디
    있는지 모르면 노선 전체를 확인하지 않는다.
    """
    reviewed = REVIEWED_ROUTES.get(route) == route_fingerprint(stops)
    neighbors = trains.neighbors()
    groups: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for stop in stops:
        groups[(stop["route_code"], stop["sequence"])].append(stop)

    def station_id(stop: Mapping[str, Any]) -> int | None:
        ids = {row_id for row_id, *identity in stations if same_station(stop, *identity)}
        return ids.pop() if len(ids) == 1 else None

    unseen = {row_id for row_id, *_ in stations if not neighbors.serving.get(row_id)}
    located = {row_id: key for key, group in groups.items() for stop in group
               for row_id, *identity in stations if row_id in unseen and same_station(stop, *identity)}
    doubtful = {(code, sequence + step) for code, sequence in located.values() for step in (-1, 0, 1)}

    def verified(stop: dict[str, Any]) -> bool:
        here = groups[(stop["route_code"], stop["sequence"])]
        following = groups.get((stop["route_code"], stop["sequence"] + 1), [])
        if len(here) != 1 or len(following) != 1:
            return False
        names = _plain(stop["station_name"]), _plain(following[0]["station_name"])
        if not all(names) or names[0] == names[1]:
            return False  # 운영기관 경계역은 같은 역이 두 순번으로 실릴 수 있다.
        pair = frozenset((item["operator_code"], item["station_code"]) for item in (stop, following[0]))
        if (*route, pair) in NOT_ADJACENT:
            return False
        if reviewed:
            return True
        if len(located) < len(unseen) or {(stop["route_code"], stop["sequence"] + step) for step in (0, 1)} & doubtful:
            return False
        first, second = station_id(stop), station_id(following[0])
        return first is not None and second is not None and neighbors.confirmed(first, second)

    return [{**stop, "next_verified": verified(stop)} for stop in stops]
