"""도시철도 역 상세 service export: 노선 순서, 앞뒤 역 판정, 역 파일 시설, 자료 없음 구분."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from test_service_exports import HEADERS, LOOPBACK_CLIENT, TOKEN, _run

from app.main import create_app
from app.models import KricRouteSnapshot, KricStationCode, RailStationReference, ReferenceExportState
from app.services.general_rail_reference import KRIC_GENERAL_SCOPE, KRIC_GENERAL_SOURCE
from app.services.rail_maritime_collection import KRIC_FILE_SOURCE

NOW = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)
GENERAL_KEY = KRIC_GENERAL_SOURCE + ":NAT010000"
#: 2호선 실응답(2026-12-22)의 신정지선 부근과 양 끝, 6호선 응암 순환 부근, 부산 1호선 앞자리 0 코드.
LINE2 = [(1, "201", "시청"), (2, "243", "충정로"), (11, "234", "신도림"), (12, "233", "대림"), (12, "247", "도림천"),
         (13, "232", "구로디지털단지"), (43, "202", "을지로입구")]
LINE6 = [(1, "2611", "응암"), (2, "2612", "역촌"), (6, "2616", "구산"), (7, "2617", "새절"), (8, "2618", "증산")]
BUSAN1 = [(24, "0118", "범내골"), (25, "0119", "서면"), (26, "0120", "부전")]
RAW = {"환승역 여부": "가능", "유실물 취급여부": "없음", "안전발판 유무": "있음", "스크린도어 설치유무": "O", "승강장 연결여부": ""}


def _key(line, name):
    return f"운영기관|{line}|{name}"


def _get(client, key, **headers):
    return client.get("/v1/service/exports/rail-stations/{}/detail".format(quote(key, safe="")),
                      headers={**HEADERS, **headers})


def _stops(rows, line, operator):
    return [{"route_code": line, "route_name": f"{line}호선", "sequence": sequence, "operator_code": operator,
             "station_code": code, "station_name": name} for sequence, code, name in rows]


async def _seed(session):
    members = []
    for operator, area, line, rows in (("S1", "01", "2", LINE2), ("S1", "01", "6", LINE6), ("BS", "02", "1", BUSAN1)):
        for _, code, name in rows:
            place = RailStationReference(
                source=KRIC_FILE_SOURCE, identity_key=_key(line, name), station_name=name, operating_line_name=f"{line}호선",
                rail_operator_name="운영기관", first_seen_at=NOW, last_seen_at=NOW, raw_item_json=RAW,
                data_reference_date="20260531")
            session.add(place)
            await session.flush()
            if name != "충정로":  # 저장돼 있지만 철도역 export가 내지 않는 역
                members.append(place.id)
            session.add(KricStationCode(
                operator_code=operator, line_code=line, station_code=code.lstrip("0"), operator_name="운영기관",
                line_name=f"{line}호선", station_name=name, rail_station_id=place.id, active=True, last_seen_at=NOW))
        session.add(KricRouteSnapshot(area_code=area, line_code=line, attempted_at=NOW, outcome="stored",
                                      collected_at=NOW - timedelta(days=1), stops_json=_stops(rows, line, operator)))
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


def test_neighbors_use_only_unambiguous_source_sequences(client):
    # 번호가 이어지지 않아도(201 → 243) 원천 순번이 이웃을 정한다.
    assert _neighbors(client, "2", "시청") == (("list_end", None), ("known", "충정로"))
    # 지선이 갈라지는 순번에서는 앞뒤를 고르지 않는다.
    assert _neighbors(client, "2", "신도림") == (("sequence_gap", None), ("branched", None))
    assert _neighbors(client, "2", "도림천") == (("branched", None), ("branched", None))
    assert _neighbors(client, "2", "구로디지털단지") == (("branched", None), ("sequence_gap", None))
    assert _neighbors(client, "2", "을지로입구") == (("sequence_gap", None), ("list_end", None))
    # 6호선 응암 순환은 순번이 이어져도 구산 다음이 새절이 아니다.
    assert _neighbors(client, "6", "구산") == (("sequence_gap", None), ("not_adjacent", None))
    assert _neighbors(client, "6", "새절") == (("not_adjacent", None), ("known", "증산"))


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
        await session.execute(update(KricRouteSnapshot).values(collected_at=NOW - timedelta(days=14, seconds=1),
                                                               outcome="error"))
    _run(client, age)
    body = _get(client, _key("2", "시청")).json()
    assert (body["routes"]["status"], body["routes"]["stale"], body["routes"]["collection_status"]) == ("stored", True, "error")
    assert body["meta"]["source_status"] == "stale"


def test_facilities_separate_absent_from_unknown(client):
    body = _get(client, _key("2", "시청")).json()
    assert {row["code"]: (row["available"], row["source_value"]) for row in body["facilities"]} == {
        "transfer": (True, "가능"), "lost_and_found": (False, "없음"), "safety_step": (True, "있음"),
        "screen_door": (None, "O"), "platform_connection": (None, None)}
    assert body["facilities_reference_date"] == "20260531"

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
    assert denied.status_code == 404 and "code" not in denied.json()
