"""도시철도 역 상세 service export: 노선 순서, 앞뒤 역 판정, 역 파일 시설, 자료 없음 구분."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from test_service_exports import HEADERS, LOOPBACK_CLIENT, TOKEN, _run

from app.main import create_app
from app.models import (
    KricRouteSnapshot, KricStationCode, RailAmenityFile, RailAmenityStation, RailStationReference, ReferenceExportState,
)
from app.services.general_rail_reference import KRIC_GENERAL_SCOPE, KRIC_GENERAL_SOURCE
from app.services.rail_maritime_collection import KRIC_FILE_SOURCE

NOW = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)
GENERAL_KEY = KRIC_GENERAL_SOURCE + ":NAT010000"
#: 2호선 실응답(2026-12-22)의 신정지선 부근과 양 끝, 6호선 응암 순환 부근, 부산 1호선 앞자리 0 코드.
LINE2 = [(1, "201", "시청"), (2, "243", "충정로"), (11, "234", "신도림"), (12, "233", "대림"), (12, "247", "도림천"),
         (13, "232", "구로디지털단지"), (43, "202", "을지로입구")]
LINE6 = [(1, "2611", "응암"), (2, "2612", "역촌"), (6, "2616", "구산"), (7, "2617", "새절"), (8, "2618", "증산")]
BUSAN1 = [(24, "0118", "범내골"), (25, "0119", "서면"), (26, "0120", "부전")]
#: 역 파일(2026-12-22)의 2호선 강남 값.
RAW = {"환승역 여부": "O", "환승노선명": "신분당선", "유실물 취급여부": "없음", "안전발판 유무": "있음",
       "스크린도어 설치유무": "있음", "승강장 연결여부": None}
#: 순번은 이어지지만 시간표로 이웃임을 확인하지 못한 역(다음 역 쪽).
UNVERIFIED = {"구산"}
SEEN, FILE_SEEN = NOW - timedelta(days=1), NOW - timedelta(hours=5)


def _key(line, name):
    return f"운영기관|{line}|{name}"


def _get(client, key, **headers):
    return client.get("/v1/service/exports/rail-stations/{}/detail".format(quote(key, safe="")),
                      headers={**HEADERS, **headers})


def _stops(rows, line, operator):
    return [{"route_code": line, "route_name": f"{line}호선", "sequence": sequence, "operator_code": operator,
             "station_code": code, "station_name": name, "next_verified": name not in UNVERIFIED}
            for sequence, code, name in rows]


async def _seed(session):
    members = []
    for operator, area, line, rows in (("S1", "01", "2", LINE2), ("S1", "01", "6", LINE6), ("BS", "02", "1", BUSAN1)):
        for _, code, name in rows:
            place = RailStationReference(
                source=KRIC_FILE_SOURCE, identity_key=_key(line, name), station_name=name, operating_line_name=f"{line}호선",
                rail_operator_name="운영기관", first_seen_at=NOW, last_seen_at=FILE_SEEN, raw_item_json=RAW,
                data_reference_date="20260531")
            session.add(place)
            await session.flush()
            if name != "충정로":  # 저장돼 있지만 철도역 export가 내지 않는 역
                members.append(place.id)
            session.add(KricStationCode(
                operator_code=operator, line_code=line, station_code=code.lstrip("0"), operator_name="운영기관",
                line_name=f"{line}호선", station_name=name, rail_station_id=place.id, active=True, last_seen_at=NOW))
        session.add(KricRouteSnapshot(area_code=area, line_code=line, attempted_at=NOW, outcome="stored",
                                      collected_at=SEEN, stops_json=_stops(rows, line, operator)))
    general = RailStationReference(source=KRIC_GENERAL_SOURCE, identity_key=GENERAL_KEY, station_name="서울",
                                   first_seen_at=NOW, last_seen_at=NOW)
    session.add(general)
    await session.flush()
    for scope, ids in (("nationwide", members), (KRIC_GENERAL_SCOPE, [general.id])):
        session.add(ReferenceExportState(kind="rail-station", scope_key=scope, generation="g1", attempt_order=1,
                                         confirmed_at=NOW, member_ids=ids, proof={"complete": True}, last_attempt_at=NOW))


@pytest.fixture
def client(test_settings, monkeypatch):
    monkeypatch.setattr("app.services.export_rail_station.now_utc", lambda: NOW)
    test_settings.transport_service_export_token = TOKEN
    test_settings.trusted_hosts_csv = "testserver,127.0.0.1"
    with TestClient(create_app(test_settings), client=LOOPBACK_CLIENT) as test_client:
        _run(test_client, _seed)
        yield test_client


def _route(client, line, name):
    body = _get(client, _key(line, name)).json()
    assert body["routes"]["status"] == "stored", body
    (route,) = body["routes"]["routes"]
    return route


def _neighbors(client, line, name):
    route = _route(client, line, name)
    return tuple((side["status"], side["stop"] and side["stop"]["station_name"])
                 for side in (route["previous"], route["next"]))


def test_neighbors_need_one_verified_stop_on_the_next_sequence(client):
    # 번호가 이어지지 않아도(201 → 243) 원천 순번이 이웃을 정한다.
    assert _neighbors(client, "2", "시청") == (("list_end", None), ("known", "충정로"))
    # 지선이 갈라지는 순번에서는 앞뒤를 고르지 않는다.
    assert _neighbors(client, "2", "신도림") == (("sequence_gap", None), ("branched", None))
    assert _neighbors(client, "2", "도림천") == (("branched", None), ("branched", None))
    assert _neighbors(client, "2", "구로디지털단지") == (("branched", None), ("sequence_gap", None))
    assert _neighbors(client, "2", "을지로입구") == (("sequence_gap", None), ("list_end", None))
    # 6호선 응암 순환은 순번이 이어져도 구산 다음이 새절이 아니다. 순서 목록은 그대로 준다.
    assert _neighbors(client, "6", "구산") == (("sequence_gap", None), ("unverified", None))
    assert _neighbors(client, "6", "새절") == (("unverified", None), ("known", "증산"))
    assert len(_route(client, "6", "구산")["stops"]) == len(LINE6)

    async def forget(session):  # 확인 결과가 없는 저장본은 모두 미확인이다.
        row = await session.get(KricRouteSnapshot, ("01", "6"))
        row.stops_json = [{key: value for key, value in stop.items() if key != "next_verified"} for stop in row.stops_json]
    _run(client, forget)
    assert _neighbors(client, "6", "새절") == (("unverified", None), ("unverified", None))


def test_branches_name_the_only_neighbor_and_list_the_rest(client):
    def links(*rows):
        return [{"operator_code": "S1", "station_code": code, "verified": verified} for code, verified in rows]

    def save(by_name, end=None):
        async def change(session):
            row = await session.get(KricRouteSnapshot, ("01", "2"))
            row.stops_json = [{**stop, "next_links": links(*by_name[stop["station_name"]]), "branch_end": stop["station_name"] == end}
                              if stop["station_name"] in by_name else
                              {key: value for key, value in stop.items() if key != "next_links"} for stop in row.stops_json]
        _run(client, change)

    # 본선만 이웃임을 확인했고 지선은 근거가 없다. 하나로 줄이지 않고 확인된 역만 목록으로 준다.
    save({"신도림": [("233", True), ("247", None)], "대림": [("232", True)], "도림천": []})
    route = _route(client, "2", "신도림")
    assert (route["next"]["status"], route["next"]["stop"]) == ("branched", None)
    assert [(stop["station_name"], stop["identity_key"]) for stop in route["next"]["stops"]] == [("대림", _key("2", "대림"))]
    assert route["previous"] == {"status": "sequence_gap", "stop": None, "stops": []}
    # 이웃일 수 있는 역이 하나이고 확인했으면 앞뒤 역이다. 이웃이 아닌 지선 역은 후보에서 빠진다.
    assert _neighbors(client, "2", "대림") == (("known", "신도림"), ("known", "구로디지털단지"))
    assert _neighbors(client, "2", "구로디지털단지")[0] == ("known", "대림")
    assert _neighbors(client, "2", "도림천") == (("branched", None), ("branched", None))
    # 둘 다 확인되면 실제로 갈라지는 역이다.
    save({"신도림": [("233", True), ("247", True)]})
    side = _route(client, "2", "신도림")["next"]
    assert (side["status"], [stop["station_name"] for stop in side["stops"]]) == ("branched", ["대림", "도림천"])
    assert _neighbors(client, "2", "도림천")[0] == ("known", "신도림")
    # 지선이 끝나는 역은 후보가 없는 쪽이 끝이다. 표시가 없거나 후보가 남으면 끝이라고 하지 않는다.
    save({"신도림": [("233", True), ("247", True)], "도림천": []}, end="도림천")
    assert _neighbors(client, "2", "도림천") == (("known", "신도림"), ("list_end", None))
    save({"신도림": [("233", True), ("247", True)], "도림천": [("232", None)]}, end="도림천")
    assert _neighbors(client, "2", "도림천")[1] == ("branched", None)
    # 확인하지 못한 후보 하나는 이웃으로 내지 않는다.
    save({"신도림": [("233", None)]})
    assert _route(client, "2", "대림")["previous"] == {"status": "branched", "stop": None, "stops": []}


def test_codes_from_two_files_match_by_unique_name(client):
    async def recode(session):  # 부산 1호선 다대포 쪽처럼 두 자료의 코드가 전혀 다르다.
        await session.execute(update(KricStationCode).where(KricStationCode.station_name == "서면").values(station_code="195"))
    _run(client, recode)
    assert _neighbors(client, "1", "서면") == (("known", "범내골"), ("known", "부전"))
    keys = {stop["station_name"]: stop["identity_key"] for stop in _route(client, "1", "범내골")["stops"]}
    assert keys["서면"] == _key("1", "서면")

    async def twin(session):  # 철도역과 이어지지 않은 코드라도 같은 이름이 둘이면 정하지 않는다.
        session.add(KricStationCode(operator_code="BS", line_code="1", station_code="196", operator_name="운영기관",
                                    line_name="1호선", station_name="서면", active=True, last_seen_at=NOW))
    _run(client, twin)
    assert _get(client, _key("1", "서면")).json()["routes"]["status"] == "not_listed"


def test_repeated_station_and_shared_codes_stay_unresolved(client):
    async def change(session):
        row = await session.get(KricRouteSnapshot, ("02", "1"))
        # 같은 역이 두 순번에 실리고, 다른 운영기관이 같은 코드와 이름을 쓴다.
        row.stops_json = [*row.stops_json, {**row.stops_json[1], "sequence": 30},
                          {**row.stops_json[0], "sequence": 31, "operator_code": "XX"}]
        # 한 순번의 역에 철도역 키가 둘 연결된다.
        place = RailStationReference(source=KRIC_FILE_SOURCE, identity_key="운영기관|1|둘째", station_name="부전",
                                     first_seen_at=NOW, last_seen_at=NOW)
        session.add(place)
        await session.flush()
        session.add(KricStationCode(operator_code="BS", line_code="1", station_code="0120", operator_name="운영기관",
                                    line_name="1호선", station_name="부전", rail_station_id=place.id, active=True,
                                    last_seen_at=NOW))
        head = await session.get(ReferenceExportState, ("rail-station", "nationwide"))
        head.member_ids = [*head.member_ids, place.id]
    _run(client, change)
    route = _route(client, "1", "서면")
    assert route["station_sequence"] is None
    assert {side["status"] for side in (route["previous"], route["next"])} == {"branched"}
    keys = {(stop["sequence"], stop["operator_code"]): stop["identity_key"] for stop in route["stops"]}
    assert keys[(26, "BS")] is None and keys[(25, "BS")] == keys[(30, "BS")] == _key("1", "서면")
    assert keys[(24, "BS")] == _key("1", "범내골") and keys[(31, "XX")] is None
    # 다른 운영기관의 같은 코드는 범내골이 두 번 나온 것으로 세지 않는다.
    assert _route(client, "1", "범내골")["station_sequence"] == 24


def test_route_keeps_source_order_and_links_published_stations(client):
    route = _route(client, "2", "시청")
    assert (route["route_code"], route["station_sequence"], route["has_branches"]) == ("2", 1, True)
    assert [(stop["sequence"], stop["station_name"]) for stop in route["stops"]] == [(s, n) for s, _, n in LINE2]
    keys = {stop["station_name"]: stop["identity_key"] for stop in route["stops"]}
    assert keys["신도림"] == _key("2", "신도림") and keys["충정로"] is None


def test_zero_padded_codes_match_only_with_the_same_name(client):
    assert _neighbors(client, "1", "서면") == (("known", "범내골"), ("known", "부전"))
    assert _route(client, "1", "서면")["stops"][0]["identity_key"] == _key("1", "범내골")

    async def rename(session):
        await session.execute(update(KricStationCode).where(KricStationCode.station_name == "서면").values(station_name="다른역"))
    _run(client, rename)
    assert _get(client, _key("1", "서면")).json()["routes"]["status"] == "not_listed"


def test_missing_routes_say_why(client):
    def status(change):
        _run(client, change)
        response = _get(client, _key("2", "시청"))
        assert response.status_code == 200
        body = response.json()
        assert body["routes"]["routes"] == [] and body["meta"]["item_count"] == 0 and len(body["facilities"]) == 5
        assert body["meta"]["source_collected_at"] is None and body["meta"]["source_status"] == "ok"
        return body["routes"]["status"], body["routes"]["collection_status"]

    def never(outcome):
        async def change(session):
            await session.execute(delete(KricRouteSnapshot).where(KricRouteSnapshot.line_code == "2"))
            if outcome:
                session.add(KricRouteSnapshot(area_code="01", line_code="2", attempted_at=NOW, outcome=outcome))
        return change

    assert status(never("no_data")) == ("no_data", "no_data")
    assert status(never("error")) == ("not_collected", "error")
    assert status(never(None)) == ("not_collected", None)

    async def unlink(session):
        await session.execute(update(KricStationCode).values(rail_station_id=None))
    assert status(unlink) == ("unlinked", None)


def test_old_route_is_stale_and_failed_refresh_keeps_it(client):
    async def age(session):
        await session.execute(update(KricRouteSnapshot).values(collected_at=NOW - timedelta(days=100, seconds=1),
                                                               outcome="error"))
    _run(client, age)
    body = _get(client, _key("2", "시청")).json()
    assert (body["routes"]["status"], body["routes"]["stale"], body["routes"]["collection_status"]) == ("stored", True, "error")
    assert body["meta"]["source_status"] == "stale"


def test_facilities_separate_absent_from_unknown(client):
    body = _get(client, _key("2", "시청")).json()
    assert {row["code"]: (row["available"], row["source_value"]) for row in body["facilities"]} == {
        "transfer": (True, "O"), "lost_and_found": (False, "없음"), "safety_step": (True, "있음"),
        "screen_door": (True, "있음"), "platform_connection": (None, None)}
    assert body["facilities_reference_date"] == "20260531"
    # 시설의 저장 시각은 역 파일의 것이고 노선 순서의 것이 아니다.
    assert datetime.fromisoformat(body["facilities_collected_at"]) == FILE_SEEN
    assert datetime.fromisoformat(body["meta"]["source_collected_at"]) == SEEN

    async def other_marks(session):
        place = await session.scalar(select(RailStationReference).where(RailStationReference.identity_key == _key("2", "시청")))
        place.raw_item_json = {"환승역 여부": "불가능", "유실물 취급여부": "X", "안전발판 유무": "없음",
                               "스크린도어 설치유무": "O", "승강장 연결여부": "Y"}
    _run(client, other_marks)
    assert [(row["available"], row["source_value"]) for row in _get(client, _key("2", "시청")).json()["facilities"]] == [
        (False, "불가능"), (False, "X"), (False, "없음"), (True, "O"), (None, "Y")]

    async def forget(session):
        place = await session.scalar(select(RailStationReference).where(RailStationReference.identity_key == _key("2", "시청")))
        place.raw_item_json = None
    _run(client, forget)
    assert {row["available"] for row in _get(client, _key("2", "시청")).json()["facilities"]} == {None}


def test_keys_auth_and_etag_follow_the_timetable_export(client):
    for key, code in ((_key("2", "없는역"), "RAIL_STATION_NOT_FOUND"), (_key("2", "충정로"), "RAIL_STATION_NOT_FOUND"),
                      (GENERAL_KEY, "RAIL_STATION_DETAIL_UNSUPPORTED")):
        response = _get(client, key)
        assert response.status_code == 404 and response.json()["code"] == code
        assert response.headers["content-type"].startswith("application/problem+json")
    first = _get(client, _key("2", "시청"))
    assert first.headers["cache-control"] == "private, no-cache"
    assert _get(client, _key("2", "시청"), **{"If-None-Match": first.headers["etag"]}).status_code == 304
    denied = client.get("/v1/service/exports/rail-stations/{}/detail".format(quote(_key("2", "시청"), safe="")))
    assert denied.status_code == 404 and denied.json()["code"] == "ROUTE_NOT_FOUND"


def test_amenities_say_listed_missing_or_not_collected(client):
    def amenities():
        body = _get(client, _key("2", "시청")).json()
        assert len(body["amenities"]) == 16
        return {item["code"]: item for item in body["amenities"]}

    assert {item["status"] for item in amenities().values()} == {"not_collected"}

    async def store(session):
        for dataset_id, code, collected in ((941, "toilet", NOW), (933, "elevator", NOW), (929, "nursing_room", None)):
            session.add(RailAmenityFile(
                dataset_id=dataset_id, amenity_code=code, checked_at=NOW, outcome="stored" if collected else "error", parser_revision=1,
                collected_at=collected, modified_on=NOW.date() if collected else None, row_count=1 if collected else None))
        await session.flush()
        for dataset_id, name, key in ((941, "시청", _key("2", "시청")), (933, "신도림", _key("2", "신도림")), (933, "시청", None)):
            session.add(RailAmenityStation(
                dataset_id=dataset_id, operator_name="운영기관", line_name="2호선", station_name=name, identity_key=key,
                reference_date=NOW.date(), items_json=[
                    {"location": "대합실", "gate": "내부", "reference_date": "2026-12-22"}, {"location": "승강장", "reference_date": None}]))
    _run(client, store)
    found = amenities()
    toilet = found["toilet"]
    assert (toilet["name"], toilet["status"], toilet["reference_date"]) == ("화장실", "listed", "2026-12-22")
    assert [(item["location"], item["gate"], item["reference_date"]) for item in toilet["items"]] == [
        ("대합실", "내부", "2026-12-22"), ("승강장", None, None)]
    assert datetime.fromisoformat(toilet["collected_at"]) == NOW
    # 파일에 없는 역은 "시설 없음"이 아니라 "자료 없음"이다. 이름만 같고 잇지 못한 행은 보이지 않는다.
    assert (found["elevator"]["status"], found["elevator"]["items"], found["elevator"]["reference_date"]) == ("no_data", [], None)
    assert (found["nursing_room"]["status"], found["nursing_room"]["collected_at"]) == ("not_collected", None)
