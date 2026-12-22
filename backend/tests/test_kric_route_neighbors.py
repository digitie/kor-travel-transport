"""순번이 이어지는 두 역을 이웃으로 인정하는 근거: 열차 시간표, 또는 순서를 확인한 역 목록."""
import pytest

from app.services import kric_route_neighbors as neighbors
from app.services.kric_route_neighbors import TrainStops, clock_seconds, route_fingerprint, verify_neighbors

ROUTE = ("01", "X")


def _stop(sequence, name, code=None, operator="S1", route="X"):
    return {"route_code": route, "route_name": route, "sequence": sequence, "operator_code": operator,
            "station_code": code or name, "station_name": name}


def _trains(*runs, ends=True):
    """`runs`는 (편수, 정차 역 이름들). 역마다 2분 간격이고 열차번호는 모두 다르다."""
    trains, number = TrainStops(), 0
    for count, names in runs:
        for _ in range(count):
            number += 1
            for index, name in enumerate(names):
                trains.add(name, "8", [{"departure_time": f"{6 + index // 30:02}{index * 2 % 60:02}00", "train_number": f"T{number}",
                                        "origin_station_code": names[0] if ends else None,
                                        "terminal_station_code": names[-1] if ends else None}])
    return trains


def _verified(stops, trains, stations=None):
    stations = stations or [(stop["station_name"], stop["operator_code"], stop["station_code"], stop["station_name"])
                            for stop in stops]
    return [stop["station_name"] for stop in verify_neighbors(ROUTE, stops, stations, trains) if stop["next_verified"]]


def test_consecutive_stops_in_either_direction_confirm_neighbors():
    stops = [_stop(1, "가"), _stop(2, "나"), _stop(3, "다")]
    assert _verified(stops, _trains((1, "가나"), (1, "다나"))) == ["가", "나"]
    assert _verified(stops, _trains((1, "가나"))) == ["가"]
    assert _verified(stops, TrainStops()) == []
    # 순번이 없는 자리는 열차가 이어져도 채우지 않는다.
    assert _verified([_stop(1, "가"), _stop(3, "다")], _trains((1, "가다"))) == []


def test_split_line_branch_hole_and_repeated_station_are_not_neighbors():
    # GTX-A처럼 끊긴 두 구간. 같은 번호를 쓰는 두 운행도 시발·종착이 달라 이어지지 않는다.
    split = [_stop(4, "대곡"), _stop(5, "서울역"), _stop(6, "수서"), _stop(7, "성남")]
    assert _verified(split, _trains((5, ["대곡", "서울역"]), (5, ["수서", "성남"]))) == ["대곡", "수서"]
    reused = TrainStops()
    for number, (name, clock, origin, terminal) in enumerate((
            ("대곡", "0600", "대곡", "서울역"), ("서울역", "0610", "대곡", "서울역"),
            ("수서", "0620", "수서", "성남"), ("성남", "0630", "수서", "성남"))):
        reused.add(name, "8", [{"departure_time": clock, "train_number": "K101",
                                "origin_station_code": origin, "terminal_station_code": terminal}])
    assert _verified(split, reused) == ["대곡", "수서"]
    # 갈라진 뒤 본선 쪽 순번이 비어 지선 끝(지3)과 본선(본4)의 순번만 이어진 노선.
    hole = [_stop(1, "본1"), _stop(2, "본2"), _stop(2, "지2"), _stop(3, "지3"), _stop(4, "본4"), _stop(5, "본5")]
    assert _verified(hole, _trains((9, ["본1", "본2", "본4", "본5"]), (9, ["본1", "지2", "지3"]))) == ["본4"]
    # 두 운영기관의 경계역이 두 번 실리면 자기 자신은 이웃이 아니다.
    border = [_stop(1, "남태령"), _stop(2, "선바위(경마)", "a"), _stop(3, "선바위", "b", "KR"), _stop(4, "과천")]
    stations = [("남태령", "S1", "남태령", "남태령"), ("a", "S1", "a", "선바위(경마)"), ("b", "KR", "b", "선바위"),
                ("과천", "S1", "과천", "과천")]
    assert _verified(border, _trains((9, ["남태령", "a", "b", "과천"])), stations) == ["남태령", "선바위"]


def test_express_only_and_loops_need_every_train_to_agree():
    # 급행만 연달아 서고 완행은 그 사이 역에 선다(원천 목록에서 가운데 역이 빠진 경우).
    stops = [_stop(1, "가"), _stop(2, "다")]
    assert _verified(stops, _trains((50, "가다"), (50, "가나다"))) == []
    # 6호선 응암 순환: 구산과 새절은 순번이 이어지지만 늘 응암을 사이에 둔다.
    loop = [_stop(6, "구산"), _stop(7, "새절"), _stop(8, "증산")]
    assert _verified(loop, _trains((20, ["증산", "새절", "응암", "역촌", "구산", "응암"]),
                                   (20, ["구산", "응암", "새절", "증산"]))) == ["새절"]
    # 순환선은 한 바퀴 돌아 다시 만나도 이웃이다.
    circle = [_stop(1, "가"), _stop(2, "나"), _stop(3, "다"), _stop(4, "라")]
    assert _verified(circle, _trains((9, "가나다라가나"))) == ["가", "나", "다"]


def test_rare_source_errors_are_tolerated_up_to_one_percent():
    stops = [_stop(1, "가"), _stop(2, "나")]
    assert _verified(stops, _trains((200, "가나"), (2, "가다나"))) == ["가"]
    assert _verified(stops, _trains((200, "가나"), (3, "가다나"))) == []


def test_unusable_times_and_ambiguous_stations_are_not_evidence():
    stops = [_stop(1, "가"), _stop(2, "나")]
    tied = TrainStops()
    for name in "가나":
        tied.add(name, "8", [{"departure_time": "0600", "train_number": "T1"}])
    assert _verified(stops, tied) == []
    for number in (None, ""):
        trains = TrainStops()
        trains.add("가", "8", [{"departure_time": "0600", "train_number": number}])
        trains.add("나", "8", [{"departure_time": "0602", "train_number": number}])
        assert _verified(stops, trains) == []
    other_day = TrainStops()
    other_day.add("가", "8", [{"departure_time": "0600", "train_number": "T1"}])
    other_day.add("나", "9", [{"departure_time": "0602", "train_number": "T1"}])
    assert _verified(stops, other_day) == []
    # 한 순번에 맞는 역이 둘이면 어느 역의 시간표인지 정할 수 없다. 운영기관이 다르면 같은 역이 아니다.
    trains = _trains((9, "가나"))
    assert _verified(stops, trains, [("가", "S1", "07", "가"), ("나", "S1", "나", "나")]) == []
    twins = [_stop(1, "가", "07"), _stop(2, "나")]
    assert _verified(twins, trains, [("가", "S1", "7", "가"), ("나", "S1", "나", "나")]) == ["가"]
    assert _verified(twins, trains, [("가", "S1", "7", "가"), ("짝", "S1", "007", "가"), ("나", "S1", "나", "나")]) == []
    assert _verified(twins, trains, [("가", "KR", "7", "가"), ("나", "S1", "나", "나")]) == []
    assert _verified([_stop(1, "가"), {**_stop(2, "나"), "station_name": None}], trains,
                     [("가", "S1", "가", "가"), ("나", "S1", "나", None)]) == []


@pytest.mark.parametrize(("item", "expected"), [
    ({"departure_time": "060130", "arrival_time": "060000"}, 21690), ({"departure_time": None, "arrival_time": "06:00"}, 21600),
    ({"departure_time": "000030"}, 86430), ({"departure_time": "240030"}, 86430), ({"departure_time": "025900"}, 97140),
    ({"departure_time": "030000"}, 10800), ({"departure_time": ""}, None), ({"departure_time": "6시"}, None),
])
def test_clock_after_midnight_belongs_to_the_previous_day(item, expected):
    assert clock_seconds(item) == expected


def test_reviewed_list_counts_only_while_unchanged(monkeypatch):
    stops = [_stop(1, "가"), _stop(2, "나"), _stop(3, "다")]
    monkeypatch.setitem(neighbors.REVIEWED_ROUTES, ROUTE, route_fingerprint(reversed(stops)))
    assert _verified(stops, TrainStops()) == ["가", "나"]
    for changed in ([*stops, _stop(4, "라")], stops[:2], [stops[0], _stop(2, "새역"), stops[2]],
                    [stops[0], {**stops[1], "station_code": "9"}, stops[2]], [stops[0], stops[2] | {"sequence": 2}, stops[1] | {"sequence": 3}]):
        assert _verified(changed, TrainStops()) == []
