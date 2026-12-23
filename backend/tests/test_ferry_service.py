"""PinVi용 항구 목록과 계획 시간표."""

from datetime import datetime, timedelta

import pytest
from test_service_exports import HEADERS, _run, export_client  # noqa: F401

from app.core.time_utils import SEOUL_TZ, now_utc, to_seoul
from app.models import FerryPort, FerryTimetableSnapshot
from app.services.ferry_service import departures, timetable
from app.services.rail_maritime_collection import MARITIME_SOURCE, PORT_GUIDELINE_SOURCE

PATH = "/v1/service/transport/ferry-ports"
KEY = MARITIME_SOURCE + ":SEA1"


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


def test_full_list_keeps_ports_without_coordinates_and_vanished_ones(seeded):
    client, _ = seeded
    body = client.get(PATH, headers=HEADERS).json()
    items = {row["port_key"].split(":")[1]: row for row in body["data"]["items"]}
    assert set(items) == {"SEA1", "SEA2", "SEA3", "SEA4", "SEA5"}
    # 원천에서 사라진 항구도 마지막 이름과 좌표를 준다. 저장된 여행이 열려야 한다.
    assert items["SEA5"]["retired_at"] and items["SEA5"]["coord"] == {"lon": 126.39, "lat": 34.8}
    assert items["SEA1"] == {
        "port_key": KEY, "name": "항구1", "category": "06060000", "coord": {"lon": 126.38, "lat": 34.78},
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
    assert data == {"port_key": KEY, "port_name": "항구1", "service_date": today.isoformat(), "status": "available",
                    "stale": False, "source_name": "국내선박운항정보", "operation_status_basis": "timetable_only"}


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
