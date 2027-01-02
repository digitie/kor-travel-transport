"""PinVi용 항구 목록과 계획 시간표."""

from datetime import datetime, timedelta
from uuid import UUID

import pytest
from test_service_exports import HEADERS, _run, export_client  # noqa: F401

from app.core.time_utils import SEOUL_TZ, now_utc, to_seoul
from app.models import FerryPort, FerryTimetableSnapshot, MobilityRecord
from app.services import ferry_forecast, ferry_service
from app.services.ferry_service import FOREIGN_PORTS, MAP_IDS, departures, feature_ids, timetable
from app.services.rail_maritime_collection import MARITIME_SOURCE, PORT_GUIDELINE_SOURCE

PATH = "/v1/service/transport/ferry-ports"
KEY = MARITIME_SOURCE + ":SEA1"
#: `SEA1`의 장소 번호. 규칙이 바뀌면 저장된 여행이 항구를 잃으므로 값을 그대로 적는다.
NEW_ID = "460967ea-4e6b-5ef3-933e-e11b1d0cd260"


def _item(at, vessel, to, fare="1000"):
    return {"vessel_name": vessel, "departure_port_name": "출발", "arrival_port_name": to,
            "departure_planned_time": at, "arrival_planned_time": at, "fare": fare}


def _port(number, seen, *, lat=None, lon=None, source=None, raw=None):
    return FerryPort(source=MARITIME_SOURCE, port_id=f"SEA{number}", port_name=f"항구{number}", latitude=lat, longitude=lon,
                     location_source=source, location_point_count=int(lat is not None), raw_item_json=raw or {},
                     first_seen_at=seen, last_seen_at=seen)


def _saved(number, day, items, at):
    return FerryTimetableSnapshot(source=MARITIME_SOURCE, departure_port_id=f"SEA{number}", service_date=day,
                                  collected_at=at, items_json=items)


@pytest.fixture
def seeded(export_client):  # noqa: F811
    now = now_utc()
    today = to_seoul(now).date()
    stamp = today.strftime("%Y%m%d")

    async def seed(session):
        session.add_all([
            _port(1, now, lat=34.78, lon=126.38, source="kakao_place",
                  raw={"_kakao_place": {"address": "전남광주통합특별시 목포시"}, "_vworld_place": {"address": "다른 곳"}}),
            _port(2, now, lat=34.9, lon=126.4, source="komsa_port_call"),
            _port(3, now),
            _port(4, now, lat=34.8, lon=126.39, source=PORT_GUIDELINE_SOURCE),
            _port(5, now - timedelta(days=30), lat=34.8, lon=126.39, source="komsa_port_call"),
            _saved(1, today, [_item(stamp + "0830", "가호", "나도"), _item(stamp + "0830", "가호", "가도", "0")], now),
            _saved(2, today, [], now - timedelta(hours=31)),
            _saved(2, today + timedelta(days=1), [], now - timedelta(hours=31)),
        ])

    _run(export_client, seed)
    return export_client, today


def test_estimated_pier_has_no_coordinate_for_other_apps():
    ports = {}
    for row in (_port(1, now_utc(), lat=34.7, lon=127.7, source="public_pier_estimate"), _port(2, now_utc(), lat=34.7, lon=127.7, source="public_pier")):
        found = ferry_service._row(row, 1, False)
        ports[row.port_id] = (found["coord"] is not None, found["coord_source"])
    assert ports == {"SEA1": (False, None), "SEA2": (True, "public_pier")}


def test_full_list_keeps_ports_without_coordinates_and_vanished_ones(seeded):
    client, _ = seeded
    body = client.get(PATH, headers=HEADERS).json()
    items = {row["port_key"].split(":")[1]: row for row in body["data"]["items"]}
    assert set(items) == {"SEA1", "SEA2", "SEA3", "SEA4", "SEA5"}
    # 원천에서 사라진 항구도 마지막 이름과 좌표를 준다. 저장된 여행이 열려야 한다.
    assert items["SEA5"]["retired_at"] and items["SEA5"]["coord"] == {"lon": 126.39, "lat": 34.8}
    assert items["SEA1"] == {
        "port_key": KEY, "feature_id": NEW_ID, "previous_feature_ids": [], "name": "항구1", "category": "06060000", "coord": {"lon": 126.38, "lat": 34.78},
        "coord_source": "kakao_place", "address": {"road": None, "jibun": "전남광주통합특별시 목포시", "bjd_code": None},
        "has_departures": True, "retired_at": None, "distance_m": None,
    }
    assert items["SEA2"]["has_departures"] is False and items["SEA3"]["has_departures"] is None
    # 좌표를 모르는 항구와 항로 안내 점만 있는 항구는 좌표도 출처도 주지 않는다.
    assert all(items[key]["coord"] is None and items[key]["coord_source"] is None for key in ("SEA3", "SEA4"))
    assert body["data"]["freshness"]["item_count"] == 5 and not body["data"]["freshness"]["stale"]


def test_port_list_by_area_near_and_cursor(seeded):
    client, _ = seeded
    area = client.get(PATH, headers=HEADERS, params=dict(min_lon=126, min_lat=34, max_lon=127, max_lat=35)).json()["data"]
    assert {row["port_key"] for row in area["items"]} == {KEY, MARITIME_SOURCE + ":SEA2"}
    near = client.get(PATH, headers=HEADERS, params=dict(lon=126.38, lat=34.78, radius_m=500)).json()["data"]["items"]
    assert [(row["port_key"], row["distance_m"]) for row in near] == [(KEY, 0)]
    first = client.get(PATH + "?limit=3", headers=HEADERS).json()
    rest = client.get(PATH, headers=HEADERS, params=dict(limit=3, cursor=first["meta"]["page"]["next_cursor"])).json()
    assert len(first["data"]["items"]) == 3 and len(rest["data"]["items"]) == 2
    assert rest["meta"]["page"]["next_cursor"] is None and first["data"]["freshness"]["item_count"] == 5


def test_routes_need_the_service_token_and_loaded_ports(export_client):  # noqa: F811
    for path in (PATH, f"{PATH}/{KEY}/timetable"):
        assert export_client.get(path).status_code == 404
    empty = export_client.get(PATH, headers=HEADERS)
    assert empty.status_code == 503 and empty.json()["code"] == "TRANSPORT_STATE_NOT_LOADED"


def test_timetable_groups_destinations_and_says_it_is_only_a_plan(seeded):
    client, today = seeded
    data = client.get(f"{PATH}/{KEY}/timetable", headers=HEADERS).json()["data"]
    at = datetime(today.year, today.month, today.day, 8, 30, tzinfo=SEOUL_TZ)
    (departure,) = data.pop("departures")
    assert datetime.fromisoformat(departure["departure_time"]) == at and departure["vessel_name"] == "가호"
    # 0원은 무료가 아니라 모르는 값이다. 도착 시각은 목적지별 값이 아니어서 주지 않는다.
    assert departure["destinations"] == [{"port_name": "가도", "fare_krw": None}, {"port_name": "나도", "fare_krw": 1000}]
    assert "arrival" not in str(departure)
    assert data.pop("collected_at")
    assert data == {"port_key": KEY, "feature_id": NEW_ID, "previous_feature_ids": [], "port_name": "항구1", "service_date": today.isoformat(), "status": "available",
                    "stale": False, "source_name": "국내선박운항정보", "operation_status_basis": "timetable_only",
                    "forecast_collected_at": None, "forecast_source_name": None, "notices": []}
    assert (departure["forecast_status"], departure["forecast_reason"]) == ("unknown", None)


def test_timetable_tells_no_departures_from_not_collected(seeded):
    client, today = seeded

    def read(port, day):
        return client.get(f"{PATH}/{MARITIME_SOURCE}:{port}/timetable", headers=HEADERS, params={"date": day.isoformat()})

    old = read("SEA2", today).json()["data"]
    assert old["status"] == "no_departures" and old["stale"] and old["departures"] == []
    # 같은 나이라도 내일 자료는 다시 받지 않는 것이 정상이다.
    assert read("SEA2", today + timedelta(days=1)).json()["data"]["stale"] is False
    unknown = read("SEA3", today).json()["data"]
    assert unknown["status"] == "not_collected" and unknown["collected_at"] is None and unknown["stale"] is False
    assert read("SEA9", today).json()["code"] == "NOT_FOUND"
    for day in (today - timedelta(days=1), today + timedelta(days=10)):
        assert read("SEA1", day).status_code == 422


def test_unreadable_rows_are_not_shown_as_no_departures():
    good, bad = _item("202612230700", "가호", "나도"), _item("", "가호", "나도")
    assert len(departures([bad, good])) == 1
    with pytest.raises(ValueError):
        departures([bad])
    assert departures([]) == []


def test_default_day_is_the_korean_day(seeded):
    client, today = seeded

    async def read(session):
        # 한국 날짜로 오늘이 막 시작한 시각에도 오늘 기준(30시간)을 쓴다.
        midnight = datetime(today.year, today.month, today.day, 0, 5, tzinfo=SEOUL_TZ)
        return await timetable(session, KEY, today, now=midnight + timedelta(days=1, hours=8))

    assert _run(client, read)["service_date"] == today


def test_place_ids_keep_the_map_numbers_and_never_collide():
    # Map이 쓰던 번호는 규칙으로 다시 만들 수 없다. 표가 줄거나 바뀌면 저장된 여행이 항구를 잃는다.
    assert len(MAP_IDS) == 137
    assert feature_ids(MARITIME_SOURCE, "SEA10050") == {
        "feature_id": "01a1c3a2-43fa-74ec-9447-74248879489e", "previous_feature_ids": ["f_2872038021_p_028b0a4c480e33ab"]}
    ids = [row["feature_id"] for row in MAP_IDS.values()]
    assert all(str(UUID(value)) == value for value in ids)
    ruled = [feature_ids("other", key)["feature_id"] for key in MAP_IDS] + [feature_ids(MARITIME_SOURCE, "SEA1")["feature_id"]]
    old = [row["previous_feature_id"] for row in MAP_IDS.values()]
    assert len({*ids, *ruled, *old}) == len(ids) + len(ruled) + len(old)


def test_admin_list_counts_only_domestic_ports_with_departures(seeded):
    client, today = seeded

    async def seed(session):
        foreign = _port(7, now_utc())
        foreign.port_name = min(FOREIGN_PORTS)
        rows = [_item(today.strftime("%Y%m%d") + "0900", "나호", "다도")]
        session.add_all([foreign, _saved(7, today, rows, now_utc()), _saved(3, today, rows * 3, now_utc()), _saved(4, today, rows, now_utc())])

    _run(client, seed)
    path = "/v1/transport/features/places"
    params = {"kind": "ferry_port", "include_unlocated": True, "limit": 5000}
    items = {row["provider_id"]: row for row in client.get(path, params=params).json()["items"]}
    assert {key: row.get("daily_departures") for key, row in items.items() if row["location_needed"]} == {"SEA3": 3, "SEA4": 1}
    assert items["SEA7"]["subtitle"] == "외국 항구" and items["SEA1"]["daily_departures"] == 2
    located = client.get(path, params={"kind": "ferry_port"}).json()["items"]
    assert located and not any({"location_needed", "daily_departures"} & set(row) for row in located)


def _forecast(ordinal, day, vessel, at, port="F000", *, received, **values):
    row = {"forecast_date": day.strftime("%Y%m%d"), "vessel_name": vessel, "departure_time": at, "departure_port_code": port,
           "operation_type_name": "정상", "operation_flag": "Y"}
    return MobilityRecord(dataset="forecast", ordinal=ordinal, collected_at=received, match_key=None, search_text="", payload=row | values)


def _off(**values):
    return {"operation_type_name": "비운항", "operation_flag": None, "non_operation_flag": "Y", **values}


def _mokpo(client, today, rows, sailings):
    """목포(`F000`)의 오늘 시간표와 예보를 넣고 읽는다."""
    now = now_utc()

    async def seed(session):
        port = _port(31010, now)
        port.port_name = "목포"
        items = [_item(today.strftime("%Y%m%d") + at, vessel, "가도") for vessel, at in sailings]
        session.add_all([port, _saved(31010, today, items, now), _saved(31010, today + timedelta(days=1), items and [
            _item((today + timedelta(days=1)).strftime("%Y%m%d") + at, vessel, "가도") for vessel, at in sailings], now),
            *(_forecast(index, received=now, **row) for index, row in enumerate(rows))])

    _run(client, seed)
    path = f"{PATH}/{MARITIME_SOURCE}:SEA31010/timetable"

    def read(day):
        data = client.get(path, headers=HEADERS, params={"date": day.isoformat()}).json()["data"]
        return data, [(row["vessel_name"], row["forecast_status"], row["forecast_reason"]) for row in data["departures"]]
    return read


def test_forecast_is_attached_only_when_port_vessel_and_minute_agree(seeded):
    client, today = seeded
    read = _mokpo(client, today, [
        dict(day=today, vessel="가 호", at="0700", **_off(control_reason_name="풍랑주의보")),
        dict(day=today, vessel="나호", at="800"),
        dict(day=today, vessel="다호", at="0901", **_off()),  # 1분 다르다
        dict(day=today, vessel="라호", at="1000", port="F028", **_off()),  # 다른 항구에서 떠난다
        dict(day=today, vessel="마호", at="1100", review_flag="Y"),  # 띄울지 검토 중이다
        dict(day=today, vessel="바호", at="1200", operation_type_name=None, operation_flag=None),  # 판정이 없다
    ], [("가호", "0700"), ("나호(100톤)", "0800"), ("다호", "0900"), ("라호", "1000"), ("마호", "1100"), ("바호", "1200")])
    data, rows = read(today)
    assert rows == [("가호", "not_operating", "풍랑주의보"), ("나호(100톤)", "operating", None), ("다호", "unknown", None),
                    ("라호", "unknown", None), ("마호", "unknown", None), ("바호", "unknown", None)]
    assert data["forecast_collected_at"] and data["forecast_source_name"] == ferry_forecast.FORECAST_SOURCE_NAME
    # 계획 시간표라는 뜻은 그대로다. 이 값을 보는 소비자가 깨지지 않는다.
    assert data["operation_status_basis"] == "timetable_only"


@pytest.mark.parametrize(("row", "expected"), [
    ({"operation_type_name": "비운", "non_operation_flag": "Y", "non_operation_reason_name": "선박정비"}, "not_operating"),
    ({"operation_type_name": "비운", "non_operation_reason_name": "휴항(30일 미만)"}, "not_operating"),  # 표시 없이 사유만 온다
    ({"operation_type_name": "비운"}, "unknown"),
    ({"operation_type_name": "비운", "non_operation_reason_name": "기타", "operation_flag": "Y"}, "operating"),
    ({"operation_type_name": "통제", "cancellation_flag": "Y", "control_reason_name": "풍랑주의보"}, "not_operating"),
    ({"operation_type_name": "통제", "review_flag": "Y"}, "unknown"),
    ({"operation_type_name": "정상", "cancellation_flag": "Y"}, "unknown"),  # 구분과 표시가 어긋난다
    ({"operation_type_name": "정상", "review_flag": "Y"}, "unknown"),
    ({"operation_type_name": "증회", "operation_flag": "Y"}, "operating"),
])
def test_forecast_status_follows_the_values_the_source_sends(row, expected):
    assert ferry_forecast._status(row) == expected


def test_forecast_of_another_day_says_nothing(seeded):
    client, today = seeded
    read = _mokpo(client, today, [dict(day=today - timedelta(days=1), vessel="가호", at="0700", **_off())], [("가호", "0700")])
    for day in (today, today + timedelta(days=1)):
        data, rows = read(day)
        assert rows == [("가호", "unknown", None)] and data["forecast_collected_at"] is None and data["forecast_source_name"] is None


def test_ambiguous_forecast_or_timetable_is_not_attached(seeded):
    client, today = seeded
    read = _mokpo(client, today, [
        dict(day=today, vessel="가호", at="0700", **_off()), dict(day=today, vessel="가호(신)", at="0700"),
        dict(day=today, vessel="나호", at="0800", **_off()),
        dict(day=today, vessel="다호", at="0900", **_off(operation_flag="Y")),  # 뜬다와 안 뜬다가 함께 왔다
    ], [("가호", "0700"), ("나호", "0800"), ("나호(신)", "0800"), ("다호", "0900")])
    assert {status for _, status, _ in read(today)[1]} == {"unknown"}


def test_forecast_codes_cover_ports_whose_two_codes_differ():
    assert ferry_forecast.port_codes(MARITIME_SOURCE, "SEA10110") == ("D059", "D015")
    assert ferry_forecast.port_codes(MARITIME_SOURCE, "SEA31010") == ("F000",)
    assert ferry_forecast.port_codes(MARITIME_SOURCE, "SEA1") == () == ferry_forecast.port_codes("other", "SEA31010")
    assert ferry_forecast.vessel_key("뉴-장보고 호") == "뉴장보고" and ferry_forecast.vessel_key(None) == ""
