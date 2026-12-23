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
    assert _verified(stops, _trains((1, "가나"), (1, "다라"))) == ["가"]
    assert _verified(stops, TrainStops()) == []
    # 순번이 없는 자리는 열차가 이어져도 채우지 않는다.
    assert _verified([_stop(1, "가"), _stop(3, "다")], _trains((1, "가다"))) == []


def test_new_station_missing_from_the_saved_route_makes_its_place_unknown():
    # 노선 순서는 3개월마다 받으므로 그사이 생긴 역은 저장된 순서에 없다.
    stops = [_stop(1, "가"), _stop(2, "나"), _stop(3, "다")]
    stations = [(name, "S1", name, name) for name in ("가", "나", "다", "새")]
    # 시간표가 아직 없으면 어디 있는 역인지 몰라 노선 전체를 확인하지 않는다.
    assert _verified(stops, _trains((9, "가나다")), stations) == []
    # 시간표를 받으면 그 역이 낀 자리만 확인되지 않는다.
    assert _verified(stops, _trains((9, "가새나다")), stations) == ["나"]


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


def test_station_without_a_timetable_is_not_skipped_over():
    """시간표가 없는 역은 열차가 그냥 지나친 것처럼 보인다. 그 역이 낄 수 있는 구간은 확인하지 않는다."""
    def rows(*names):
        return [(name, "S1", name, name) for name in names]

    # 노선 목록에 없어 어디 있는지 모르는 역이면 노선 전체를 확인하지 않는다.
    stops = [_stop(1, "가"), _stop(2, "다"), _stop(3, "라")]
    assert _verified(stops, _trains((20, "가다라"))) == ["가", "다"]
    assert _verified(stops, _trains((20, "가다라")), rows(*"가나다라")) == []
    assert _verified(stops, _trains((20, "가나다라")), rows(*"가나다라")) == ["다"]
    # 목록에 있으면 그 역과 앞뒤 역이 낀 구간만 확인하지 않는다. 열차번호 없는 시간표도 없는 것과 같다.
    line = [_stop(number, name) for number, name in enumerate("가나다라마바사", 1)]
    trains = _trains((20, "가나다마바사"))
    trains.add("라", "8", [{"departure_time": "0606", "train_number": None}])
    assert _verified(line, trains) == ["가", "바"]
    assert _verified(line, _trains((20, "가나다라마바사"))) == list("가나다라마바")


@pytest.mark.parametrize("seen", [True, False])
def test_gusan_and_saejeol_are_never_neighbors(monkeypatch, seen):
    # 응암은 6호선 목록의 1번이라 구산(6번)·새절(7번)과 순번이 떨어져 있다. 응암의 시간표가 빠져도 둘은 이웃이 아니다.
    loop = [_stop(1, "응암", "2611"), _stop(2, "역촌", "2612"), _stop(3, "불광", "2613"), _stop(4, "독바위", "2614"),
            _stop(5, "연신내", "2615"), _stop(6, "구산", "2616"), _stop(7, "새절", "2617"), _stop(8, "증산", "2618")]
    codes = {stop["station_name"]: stop["station_code"] for stop in loop}
    run = ["응암", "역촌", "불광", "독바위", "연신내", "구산", "응암", "새절", "증산"]
    trains = _trains((20, [codes[name] for name in run if seen or name != "응암"]))
    stations = [(code, "S1", code, name) for name, code in codes.items()]
    answer = [stop["station_name"] for stop in verify_neighbors(("01", "6"), loop, stations, trains) if stop["next_verified"]]
    assert answer == (["응암"] if seen else []) + (["역촌"] if seen else []) + ["불광", "독바위", "연신내", "새절"]
    # 사람이 확인한 목록이라도 거부 목록이 먼저다.
    monkeypatch.setitem(neighbors.REVIEWED_ROUTES, ("01", "6"), route_fingerprint(loop))
    assert not verify_neighbors(("01", "6"), loop, stations, trains)[5]["next_verified"]


@pytest.mark.parametrize("ends", [True, False])
def test_few_coinciding_trains_do_not_join_a_split_line(ends):
    # 끊긴 두 구간에서 열차번호가 우연히 겹친 운행. 시발·종착까지 같거나 비어 있으면 한 열차로 이어진다.
    split = [_stop(4, "대곡"), _stop(5, "서울역"), _stop(6, "수서"), _stop(7, "성남")]
    parts = (10, ["대곡", "서울역"]), (10, ["수서", "성남"])
    for count in (1, 9):
        joined = _trains(*parts, (count, ["대곡", "서울역", "수서", "성남"]), ends=ends)
        assert _verified(split, joined) == ["대곡", "수서"]
    # 급행이 지나치는 역은 완행만 서도 이웃이다. 절반은 열차가 적은 쪽으로 잰다.
    local = [_stop(1, "가"), _stop(2, "나"), _stop(3, "다")]
    assert _verified(local, _trains((90, "가다"), (10, "가나다"))) == ["가", "나"]
    # 앞 역에서 시작하는 열차와 뒤 역에서 시작하는 열차가 섞여도 절반이 이어지면 이웃이다.
    assert _verified(local[:2], _trains((5, "가나"), (5, "가바"), (5, "바나"))) == ["가"]
    assert _verified(local[:2], _trains((4, "가나"), (5, "가바"), (5, "바나"))) == []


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
    assert _verified(stops, trains, [("가", "S1", "07", "다른역"), ("나", "S1", "나", "나")]) == []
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


def _links(stops, trains, stations=None):
    """갈림 구간의 정차역 → 다음 순번의 이웃 후보. `?`는 근거가 없는 역이다."""
    stations = stations or [(stop["station_name"], stop["operator_code"], stop["station_code"], stop["station_name"])
                            for stop in stops]
    names = {stop["station_code"]: stop["station_name"] for stop in stops}
    return {stop["station_name"]: [names[link["station_code"]] + ("" if link["verified"] else "?") for link in stop["next_links"]]
            for stop in verify_neighbors(ROUTE, stops, stations, trains) if "next_links" in stop}


def test_branches_list_real_neighbors_on_the_next_sequence():
    # 5호선 강동: 본선(길동)과 지선(둔촌동)이 같은 순번에 섞여 있다.
    fork = [_stop(1, "천호"), _stop(2, "강동"), _stop(3, "길동"), _stop(3, "둔촌동"), _stop(4, "굽은다리"), _stop(4, "올림픽공원"),
            _stop(5, "명일")]
    trains = _trains((20, ["천호", "강동", "길동", "굽은다리", "명일"]), (20, ["천호", "강동", "둔촌동", "올림픽공원"]))
    assert _links(fork, trains) == {"강동": ["길동", "둔촌동"], "길동": ["굽은다리"], "둔촌동": ["올림픽공원"],
                                    "굽은다리": ["명일"], "올림픽공원": ["명일?"]}  # 갈래의 끝인지 시간표가 어긋난 것인지 가릴 수 없다.
    assert _verified(fork, trains) == ["천호"]
    # 다시 확인하면 지난 결과를 지우고 새로 적는다.
    stations = [(stop["station_name"], "S1", stop["station_code"], stop["station_name"]) for stop in fork]
    old = [{**stop, "next_links": ["지난 값"]} for stop in fork]
    assert verify_neighbors(ROUTE, old, stations, trains) == verify_neighbors(ROUTE, fork, stations, trains)


def test_a_branch_neighbor_just_over_the_conflict_limit_stays_a_candidate():
    # 둔촌동 쪽 50편 가운데 1편(2%)이 원천 오류로 다른 역을 사이에 끼고 선다. 이웃이 아니라고 지우면 길동 하나만 남아 갈림이 사라진다.
    fork = [_stop(1, "천호"), _stop(2, "강동"), _stop(3, "길동"), _stop(3, "둔촌동"), _stop(4, "굽은다리"), _stop(4, "올림픽공원")]
    trains = _trains((50, ["천호", "강동", "길동", "굽은다리"]), (49, ["천호", "강동", "둔촌동", "올림픽공원"]),
                     (1, ["강동", "천호", "둔촌동", "올림픽공원"]))
    assert _links(fork, trains)["강동"] == ["길동", "둔촌동?"]
    # 연달아 서는 열차가 없으면 이웃이 아니다.
    assert _links(fork, trains)["길동"] == ["굽은다리"]
    # 순번이 하나로 이어지는 구간은 전처럼 확인된 이웃만 준다.
    assert _verified([_stop(1, "강동"), _stop(2, "둔촌동")], trains) == []


def test_a_branch_station_that_joins_nobody_stays_a_candidate():
    # 5호선 강동. 길동의 저장본만 열차번호가 다르거나(개정 전 자료) 시각이 어긋나 연달아 서는 열차가 하나도 없다.
    fork = [_stop(1, "천호"), _stop(2, "강동"), _stop(3, "길동"), _stop(3, "둔촌동"), _stop(4, "굽은다리"), _stop(4, "올림픽공원")]
    branch = (100, ["천호", "강동", "둔촌동", "올림픽공원"])
    renumbered = _trains(branch, (100, ["천호", "강동", "굽은다리"]), (100, ["길동"]))
    assert _links(fork, renumbered)["강동"] == ["길동?", "둔촌동"]
    # 반대쪽도 같다. 굽은다리의 앞 역이 올림픽공원 쪽 하나로 좁혀지지 않는다.
    assert _links(fork, renumbered)["길동"] == ["굽은다리?", "올림픽공원?"]
    # 두 역이 저마다 이웃이 있으면 서로는 이웃이 아니다.
    assert _links(fork, _trains(branch, (100, ["천호", "강동", "길동", "굽은다리"])))["길동"] == ["굽은다리"]


def test_branch_station_without_a_timetable_stays_a_candidate():
    # 2호선 성수: 지선(용답·신답)은 시간표가 없어 이웃인지 알 수 없다. 본선은 나란한 갈래라 그대로 확인한다.
    stops = [_stop(1, "건대입구"), _stop(2, "성수"), _stop(3, "뚝섬"), _stop(3, "용답"), _stop(4, "한양대"), _stop(4, "신답"), _stop(5, "왕십리")]
    trains = _trains((20, ["건대입구", "성수", "뚝섬", "한양대", "왕십리"]))
    assert _links(stops, trains) == {"성수": ["뚝섬", "용답?"], "뚝섬": ["한양대", "신답?"], "용답": ["한양대?", "신답?"],
                                     "한양대": ["왕십리"], "신답": ["왕십리?"]}
    # 시간표 없는 역이 순번에 홀로 있으면 본선의 두 역 사이에 낄 수 있어 그 앞뒤는 갈림 구간에서도 확인하지 않는다.
    alone = [_stop(1, "가"), _stop(2, "나"), _stop(2, "다"), _stop(3, "라"), _stop(4, "마")]
    run = _trains((20, ["가", "나", "라"]), (20, ["가", "다", "라"]))
    assert _links(alone, run) == {"가": ["나", "다"], "나": ["라?"], "다": ["라?"]}
    # 어디 있는지 모르는 역이 있으면 노선 전체를 확인하지 않는다.
    everywhere = [(stop["station_name"], "S1", stop["station_code"], stop["station_name"]) for stop in stops]
    assert _links(stops, trains, [*everywhere, ("없는역", "S1", "없는역", "없는역")])["성수"] == ["뚝섬?", "용답?"]


def test_branch_never_links_denied_or_reviewed_only_pairs(monkeypatch):
    stops = [_stop(1, "가"), _stop(2, "나"), _stop(2, "다"), _stop(3, "가", "gb")]
    trains = _trains((20, ["가", "나"]), (20, ["가", "다"]))
    monkeypatch.setattr(neighbors, "NOT_ADJACENT", frozenset({(*ROUTE, frozenset({("S1", "가"), ("S1", "나")}))}))
    assert _links(stops, trains)["가"] == ["다"]
    # 확인한 목록의 지문은 순번이 한 역씩 이어지는 구간만 보증한다.
    monkeypatch.setitem(neighbors.REVIEWED_ROUTES, ROUTE, route_fingerprint(stops))
    assert _links(stops, trains)["가"] == ["다?"]


def test_codes_that_differ_match_by_name_only_when_unique():
    stops = [_stop(1, "신사", "D004", "DX"), _stop(2, "논현", "D005", "DX"), _stop(3, "강남", "D007", "DX")]
    match = neighbors.match_stations
    assert match(stops, [("DX", "D04", "신사"), ("DX", "4305", "논현"), ("DX", "D007", "다른 이름")]) == [{0}, {1}, {2}]
    # 운영기관이 다르거나, 어느 쪽이든 같은 이름이 둘이거나, 코드로 이미 이어진 역이면 잇지 않는다.
    assert match(stops[:1], [("KR", "D04", "신사")]) == [set()]
    assert match(stops[:1], [("DX", "D04", "신사"), ("DX", "D05", "신사")]) == [set()]
    assert match([*stops[:1], _stop(9, "신사", "D099", "DX")], [("DX", "D04", "신사")]) == [set(), set()]
    assert match([_stop(1, "신사", "D004", "DX"), _stop(9, "신사", "D04", "DX")], [("DX", "D04", "신사")]) == [set(), {0}]
    # 같은 역이 두 순번에 실린 것은 한 역이다. 이름이 비면 비교하지 않는다.
    assert match([stops[0], {**stops[0], "sequence": 9}], [("DX", "D04", "신사")]) == [{0}, {0}]
    assert match([{**stops[0], "station_name": None}], [("DX", "D04", None)]) == [set()]
    assert match([], []) == []


#: 2026-12-23에 저장된 2호선 역 목록: 순번/역 코드/역 이름. 성수지선과 신정지선이 본선의 순번에 섞여 있다.
LINE_2 = """
1/201/시청 2/243/충정로(경기대입구) 3/242/아현 4/241/이대 5/240/신촌 6/239/홍대입구 7/238/합정 8/237/당산 9/236/영등포구청 10/235/문래
11/234/신도림 12/233/대림(구로구청) 12/247/도림천 13/248/양천구청 13/232/구로디지털단지 14/231/신대방 14/249/신정네거리 15/230/신림
15/234-4/까치산 16/229/봉천 17/228/서울대입구(관악구청) 18/227/낙성대 19/226/사당 20/225/방배 21/224/서초 22/223/교대(법원.검찰청)
23/222/강남 24/221/역삼 25/220/선릉 26/219/삼성(무역센터) 27/218/종합운동장 28/217/잠실새내 29/216/잠실(송파구청) 30/215/잠실나루
31/214/강변(동서울터미널) 32/213/구의(광진구청) 33/212/건대입구 34/211/성수 35/210/뚝섬 35/244/용답 36/209/한양대 36/245/신답
37/250/용두(동대문구청) 37/208/왕십리 38/246/신설동 38/207/상왕십리 39/206/신당 40/205/동대문역사문화공원 41/204/을지로4가 42/203/을지로3가
43/202/을지로입구
"""
BRANCH = ("용답", "신답", "용두", "신설동", "도림천", "양천구청", "신정네거리", "까치산")


def _line_2():
    rows = [token.split("/") for token in LINE_2.split()]
    return [_stop(int(sequence), name, code, route="2") | {"route_name": "2호선"} for sequence, code, name in rows]


def _line_2_links(stops, trains):
    stations = [(stop["station_name"], "S1", stop["station_code"], stop["station_name"]) for stop in stops]
    names = {stop["station_code"]: stop["station_name"].split("(")[0] for stop in stops}
    return {names[stop["station_code"]]: [(names[link["station_code"]], link["verified"]) for link in stop["next_links"]]
            for stop in verify_neighbors(("01", "2"), stops, stations, trains) if "next_links" in stop}


def _main_line(stops):
    return [stop["station_name"] for stop in stops if not stop["station_name"].startswith(BRANCH)]


def test_line_2_branches_use_the_reviewed_order_where_no_timetable_exists():
    stops = _line_2()
    trains = _trains((20, _main_line(stops)))
    links = _line_2_links(stops, trains)
    # 본선 쪽은 하나로 정해지고, 지선이 갈라지는 두 역은 둘 다 이웃이다.
    assert links == {
        "신도림": [("대림", True), ("도림천", True)], "대림": [("구로디지털단지", True)], "구로디지털단지": [("신대방", True)],
        "신대방": [("신림", True)], "신림": [("봉천", True)], "성수": [("뚝섬", True), ("용답", True)], "뚝섬": [("한양대", True)],
        "한양대": [("왕십리", True)], "왕십리": [("상왕십리", True)], "상왕십리": [("신당", True)],
        "도림천": [("양천구청", True)], "양천구청": [("신정네거리", True)], "신정네거리": [("까치산", True)], "까치산": [],
        "용답": [("신답", True)], "신답": [("용두", True)], "용두": [("신설동", True)], "신설동": [],
    }
    # 지선 역의 자리를 알고 있으므로 지선과 순번이 맞닿은 본선 구간도 시간표로 확인한다.
    stations = [(stop["station_name"], "S1", stop["station_code"], stop["station_name"]) for stop in stops]
    single = {stop["station_name"] for stop in verify_neighbors(("01", "2"), stops, stations, trains) if stop["next_verified"]}
    assert single >= {"문래", "봉천", "건대입구", "신당"} and len(single) == 32
    assert not neighbors.outdated_reviews(("01", "2"), stops)
    saved = verify_neighbors(("01", "2"), stops, stations, trains)
    assert [stop["station_name"].split("(")[0] for stop in saved if stop.get("branch_end")] == ["까치산", "신설동"]


@pytest.mark.parametrize("change", [
    lambda stops: [{**stop, "station_name": "새이름"} if stop["station_code"] == "245" else stop for stop in stops],
    lambda stops: [stop for stop in stops if stop["station_code"] != "250"],
    lambda stops: [*stops, {**stops[0], "sequence": 44, "station_code": "299", "station_name": "새역"}],
])
def test_line_2_review_stops_applying_when_the_station_list_changes(change):
    stops = change(_line_2())
    links = _line_2_links(stops, _trains((20, _main_line(stops))))
    assert neighbors.outdated_reviews(("01", "2"), stops)
    assert ("도림천", True) not in links["신도림"] and links["대림"] != [("구로디지털단지", True)]


def test_line_2_timetable_that_disagrees_with_the_review_is_left_open():
    stops = _line_2()
    # 도림천에만 시간표가 생겼는데 신도림에 서지 않고 양천구청도 거치지 않는다.
    trains = _trains((20, _main_line(stops)), (20, ["도림천", "까치산"]))
    links = _line_2_links(stops, trains)
    assert links["신도림"] == [("대림", True), ("도림천", None)] and links["도림천"] == [("양천구청", True)]
    # 시간표가 같은 말을 하면 그대로 확인된 이웃이다.
    trains = _trains((20, _main_line(stops)), (20, ["도림천", "신도림"]))
    assert _line_2_links(stops, trains)["신도림"] == [("대림", True), ("도림천", True)]


def test_routes_without_a_review_are_never_outdated():
    assert not neighbors.outdated_reviews(ROUTE, [_stop(1, "가")])
    assert neighbors.outdated_reviews(("01", "D1"), [_stop(1, "가")])
