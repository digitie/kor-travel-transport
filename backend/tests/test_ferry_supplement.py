"""배편 보강 자료. 파일 네 가지의 글은 실제 파일에서, 기항 순서와 월별 통계의 모양은 2027-01-02 응답에서 봤다."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from kric import (
    FerryFile, FerryLicense, FerryPortFacility, FerryPortMonthlyStatistics, FerryRouteMonthlyStatistics, FerryRouteStop, KricAuthError,
    SmallFerryRoute, UlleungFerry,
)
from test_ferry_service import HEADERS, KEY, PATH, _item, _port, _run, _saved, export_client  # noqa: F401

from app.core.time_utils import now_utc, to_seoul
from app.mobility import publish
from app.models import FerryVesselSpec
from app.services import ferry_supplement, supplement_collection
from app.services import ferry_supplement_collection as ferry
from app.services.rail_maritime_collection import MARITIME_SOURCE, PORT_LINKS


def _client(**calls):
    """쪽마다 한 번 부르는 KOMSA 조회를 한 쪽으로 답한다. 값이 오류면 던진다."""
    def method(answer):
        async def call(*, page_no, num_of_rows, pagination, **params):
            pagination.complete = True
            found = answer(**params)
            if isinstance(found, Exception):
                raise found
            return found
        return call
    return SimpleNamespace(**{name: method(answer) for name, answer in calls.items()})


def _stop(order, code, name, *, operating="N1", licensed="L1"):
    return FerryRouteStop(
        licensed_route_code=licensed, licensed_route_name="목포-홍도", operating_route_code=operating, operating_route_name="목포-흑산",
        stop_order=order, port_code=code, port_name=name, stops_forward=True, stops_reverse=None)


def _port_month(month, code="F000", planned=100, operated=80, weather=20):
    return FerryPortMonthlyStatistics(departure_port_code=code, departure_month=month, planned_vessels=1, operated_vessels=1,
                                      planned_sailings=planned, operated_sailings=operated, passengers=5, weather_cancellations=weather)


def _route_month(month, code="N1", operated=9):
    return FerryRouteMonthlyStatistics(route_code=code, month=month, planned_vessels=1, operated_vessels=1, planned_sailings=10,
                                       operated_sailings=operated, passengers=5, weather_cancellations=1)


async def test_stops_become_one_ordered_route(client):
    """똑같은 줄이 겹쳐 오고, 임시 항로에는 운항항로 코드가 없다. 기항지가 하나뿐인 항로는 뺀다."""
    source, report = _client(get_ferry_route_stops=lambda: [
        _stop(2, "F010", "비금"), _stop(1, "F000", "목포"), _stop(2, "F010", "비금"),
        *(_stop(order, code, name, **which) for which in (dict(operating=None), dict(licensed="L2"))
          for order, code, name in ((1, "F000", "목포"), (2, "F010", "비금"))),
        _stop(1, "F000", "목포", licensed="L3"), _stop(1, "F000", "목포", licensed="L4"), _stop(2, "F000", "목포", licensed="L4")]), {}
    first, unnamed, other = await ferry.route_stops(client.app.state.session_factory, source, 100, report)
    assert report == {"single_stop_routes": 2}
    assert [stop["port_name"] for stop in first["stops"]] == ["목포", "비금"]
    assert unnamed["provider_id"] == "L1:목포-흑산" and other["provider_id"] == "L2:N1"


@pytest.mark.parametrize(("planned", "operated", "expected"), [(229, 160, 0.6987), (0, 0, None), (None, 1, None), (10, None, None), (10, 0, 0)])
def test_operated_ratio(planned, operated, expected):
    assert ferry.operated_ratio(planned, operated) == expected


def test_months_end_with_the_last_finished_one():
    months = ferry.past_months(date(2027, 1, 13))
    assert months[0] == "202612" and months[-1] == "202501" and len(months) == 24


async def test_each_statistics_is_saved_even_when_the_other_is_not_approved(client):
    factory, refused = client.app.state.session_factory, KricAuthError("x")
    ports, routes = (lambda month: [_port_month(month)]), (lambda month: [_route_month(month)])
    at = now_utc().replace(year=2027, month=1, day=13)

    async def read(port, route, report):
        return await ferry.monthly(factory, _client(get_ferry_port_monthly_statistics=port, get_ferry_route_monthly_statistics=route), at, 100, report)

    report = {}
    only_ports = await read(ports, lambda month: refused, report)
    assert {item["scope"] for item in only_ports} == {"port"}
    assert report == {"route_statistics": "신청 필요", "port_latest_month": "202612"}
    assert {item["scope"] for item in await read(lambda month: refused, routes, {})} == {"route"}
    with pytest.raises(KricAuthError):
        await read(lambda month: refused, lambda month: refused, {})
    async with factory.begin() as session:
        await publish(session, ferry.MONTHLY, only_ports, at)
    # 받아 오던 쪽이 거절돼도 다른 쪽은 받고, 거절된 쪽은 저장된 행을 이어 쓴다. 저장한 뒤 실패로 알린다.
    report, first = {}, at
    at += timedelta(days=31)
    both = await read(lambda month: refused, routes, report)
    # 이어 쓴 행은 처음 받은 시각을 지킨다.
    assert {(item["scope"], item["collected_at"]) for item in both} == {("port", first.isoformat()), ("route", at.isoformat())}
    assert [item for item in both if item["scope"] == "port"] == only_ports and {item["scope"] for item in both} == {"port", "route"}
    assert report["problem"] == "받아 오던 운항통계가 거절됐습니다."
    # 원천이 비운 것은 실패가 아니다. 항구 통계는 2025-09가 마지막이라 스물네 달이 지나면 실제로 빈다.
    report = {}
    both = await read(lambda month: [], routes, report)
    assert [item for item in both if item["scope"] == "port"] == only_ports
    assert report["port_statistics"] == "원천이 비어 직전 자료를 둠" and "problem" not in report
    # 새로 받은 것이 없으면 옛 행을 새 시각으로 다시 저장하지 않는다.
    with pytest.raises(KricAuthError):
        await read(lambda month: refused, lambda month: refused, {})
    with pytest.raises(ValueError, match="모두 비었습니다"):
        await read(lambda month: [], lambda month: [], {})


async def test_a_refused_side_is_saved_and_told_as_a_failure(client, monkeypatch):
    """저장은 하되 실행은 실패로 끝난다. 그래야 자료가 조용히 낡지 않는다."""
    from app.services import mobility_collection

    async def monthly(factory, source, at, limit, report):
        report["problem"] = "받아 오던 운항통계가 거절됐습니다."
        return [{"scope": "route", "code": "L1", "month": "202612"}]

    monkeypatch.setattr(ferry, "monthly", monthly)
    factory = client.app.state.session_factory
    with pytest.raises(mobility_collection.SavedWithProblem):
        await mobility_collection.collect(factory, ferry.MONTHLY, "fixture")
    async with factory() as session:
        ((row, _),) = await ferry.saved(session, ferry.MONTHLY)
    assert row["code"] == "L1"


async def test_a_month_without_any_weather_count_is_unknown(client):
    """2025-08과 2025-09의 항구 통계는 계획보다 운항이 적은데도 기상 취소가 모든 줄에서 0이었다."""
    def ports(month):
        zero = month == "202611"
        return [_port_month(month, code, weather=0 if zero or code == "F001" else 3) for code in ("F000", "F001")]

    source = _client(get_ferry_port_monthly_statistics=ports, get_ferry_route_monthly_statistics=lambda month: [_route_month(month)])
    items = await ferry.monthly(client.app.state.session_factory, source, now_utc().replace(year=2027, month=1, day=13), 100, {})
    found = {(item["month"], item["code"]): item["weather_cancellations"] for item in items if item["scope"] == "port"}
    assert found["202611", "F000"] is found["202611", "F001"] is None
    assert (found["202612", "F000"], found["202612", "F001"]) == (3, 0)


async def test_months_missing_in_the_source_are_looked_past(client):
    """2027-01-02에 항구 통계는 2025-09가 마지막이었다. 지난달이 없어도 실패가 아니다."""
    calls, report = [], {}

    def ports(month):
        calls.append(month)
        return [_port_month(month)] if month <= "202509" else []

    source = _client(get_ferry_port_monthly_statistics=ports, get_ferry_route_monthly_statistics=lambda month: [_route_month(month)])
    at = now_utc().replace(year=2027, month=1, day=13)
    items = await ferry.monthly(client.app.state.session_factory, source, at, 100, report)
    months = {scope: [item["month"] for item in items if item["scope"] == scope] for scope in ("port", "route")}
    assert months["port"][0] == "202509" and months["port"][-1] == "202501" and len(calls) == 24
    assert months["route"][0] == "202612" and len(months["route"]) == 12
    assert report["port_latest_month"] == "202509" and report["port_months_not_in_source"].startswith("202612, 202611")
    assert "passengers" not in items[0] and items[0]["operated_ratio"] == 0.8 and items[0]["weather_cancellations"] == 20


async def test_daily_limit_counts_every_page(client):
    from app.services.mobility_progress import DailyLimitReached

    source = _client(get_ferry_port_monthly_statistics=lambda month: [_port_month(month)],
                     get_ferry_route_monthly_statistics=lambda month: [_route_month(month)])
    with pytest.raises(DailyLimitReached):
        await ferry.monthly(client.app.state.session_factory, source, now_utc(), 5, {})


def _small(name, distance):
    return SmallFerryRoute(name=name, departure_name="가", arrival_name="나", departure_address=None, arrival_address=None,
                           distance_km=distance, mooring_name=None)


async def test_small_ferries_leave_out_docks_closed_to_the_public():
    async def routes():
        return FerryFile("15068276", "유도선", date(2026, 9, 1), (
            _small("국동-외동", 0.5), _small("GS칼텍스 해상출하부두-유류돌핀부두", 1), _small("신진도-국방과학연구소", 9), _small("청호동-중앙동", 60)))

    report = {}
    items = await ferry.small_ferries(SimpleNamespace(small_ferry_routes=routes), report)
    assert [(item["name"], item["distance_km"]) for item in items] == [("국동-외동", 0.5), ("청호동-중앙동", None)]
    assert items[0]["reference_date"] == "2026-09-01" and report == {"restricted": 2}


@pytest.mark.parametrize(("site", "expected"), [
    ("www.daezer.com", "http://www.daezer.com"), ("https://a.kr/", "http://a.kr"), (None, None), ("전화 예약", None), ("a.kr/x?y", None)])
def test_booking_url_is_a_plain_host(site, expected):
    assert ferry.booking_url(site) == expected


def _license(number, name, vehicles):
    return FerryLicense(
        vessel_number=number, vessel_name=name, operator_name=None, licensed_route_name="목포-홍도", branch_name=None, vessel_type=None,
        gross_tonnage=None, launched_on=date(2010, 1, 1), passenger_capacity=100, vehicle_capacity=vehicles, speed_knots=None)


def _files():
    def file(number, *rows):
        async def read():
            return FerryFile(number, "x", date(2026, 5, 1), rows)
        return read

    facility = dict(stop_order=1, branch_name=None, berth_type=None, residence_type=None, facility_type="대합실", facility_capacity=None,
                    ticket_office=None, vessel_names=("가호",))
    return SimpleNamespace(
        ferry_licenses=file("15134063", _license("V1", "가호", 30), _license("V9", "옛배", 10)),
        ferry_port_facilities=file("15103143", FerryPortFacility(route_name="목포-흑산", port_name="소청", **facility),
                                   FerryPortFacility(route_name="다른 항로", port_name="소청", **facility),
                                   FerryPortFacility(route_name="목포-흑산", port_name=None, **facility)),
        ulleung_ferries=file("15052157", UlleungFerry(
            departure_name="포항", arrival_name="울릉", vessel_name="가호", operator_name=None, phone=None, booking_site="www.a.kr")))


@pytest.fixture
def ports(export_client):  # noqa: F811
    """SEA1(코드를 모르는 항구)과 SEA10010(소청도, 기항지 코드 D010)."""
    now = now_utc()
    today = to_seoul(now).date()
    stamp = today.strftime("%Y%m%d")

    async def seed(session):
        session.add_all([
            _port(1, now), _port(10010, now),
            _saved(1, today, [_item(stamp + "0830", "가호", "울릉_사동"), _item(stamp + "0900", "가호", "나도"),
                              _item(stamp + "1000", "모르는배", "백령도")], now),
            _saved(10010, today, [_item(stamp + "0830", "나호", "인천")], now),
            FerryVesselSpec(vessel_code="C1", vessel_name="가 호", last_seen_at=now, failures=0, collected_at=now,
                            payload={"vessel_code": "C1", "vessel_name": "가 호", "vessel_number": "V1"}),
        ])

    _run(export_client, seed)
    return export_client


def _publish(client, dataset, items):
    async def save(session):
        await publish(session, dataset, items, now_utc())
    _run(client, save)


def test_timetable_gets_capacity_booking_and_notice_only_when_certain(ports):
    def read(key):
        return ports.get(f"{PATH}/{key}/timetable", headers=HEADERS).json()["data"]

    before = read(KEY)
    assert all(row["vehicle_capacity"] is None and row["booking_url"] is None for row in before["departures"])

    async def fill(session):
        for dataset, items in ((ferry.LICENSE, await ferry.licenses(_files())), (ferry.BOOKING, await ferry.bookings(_files()))):
            await publish(session, dataset, items, now_utc())
    _run(ports, fill)
    data = read(KEY)
    assert [(row["vessel_name"], row["vehicle_capacity"], row["booking_url"]) for row in data["departures"]] == [
        ("가호", 30, "http://www.a.kr"), ("가호", 30, None), ("모르는배", None, None)]
    # 백령도로 가는 편이 있으므로 안내가 붙는다. 금액과 자격은 없다.
    (notice,) = data["notices"]
    assert notice["url"] == "https://www.incheon.go.kr/ocean/OC030801" and notice["checked_on"] == "2027-01-02"
    assert set(notice) == {"title", "provider", "url", "checked_on"}
    assert read(MARITIME_SOURCE + ":SEA10010")["notices"] == [notice]


def test_license_list_marks_only_ships_seen_lately(ports):
    async def fill(session):
        await publish(session, ferry.LICENSE, await ferry.licenses(_files()), now_utc())
    _run(ports, fill)
    items = ports.get("/v1/transport/mobility/ferry-license").json()["items"]
    assert [(item["vessel_number"], item["in_service"]) for item in items] == [("V1", True), ("V9", None)]


def test_port_supplement_joins_by_code(ports):
    def read(key):
        return ports.get(f"{PATH}/{key}/supplement", headers=HEADERS)

    async def fill(session):
        factory = ports.app.state.session_factory
        routes = await ferry.route_stops(factory, _client(get_ferry_route_stops=lambda: [
            # N2는 N1과 기항 순서가 같고, L2에는 이 항구가 없다.
            *(_stop(order, code, name, operating=operating) for operating in ("N1", "N2") for order, code, name in
              ((1, "F000", "목포"), (2, "D010", "소청"))),
            *(_stop(order, code, name, licensed="L2") for order, code, name in ((1, "F000", "목포"), (2, "F010", "비금")))]), 100, {})
        statistics = await ferry.monthly(factory, _client(
            get_ferry_port_monthly_statistics=lambda month: [_port_month(month, code) for code in ("D010", "F000")] if month == past else [],
            get_ferry_route_monthly_statistics=lambda month: [_route_month(month, code) for code in ("L1", "L2", "N1")] if month == past else [],
        ), now_utc(), 1000, {})
        for dataset, items in ((ferry.STOPS, routes), (ferry.MONTHLY, statistics), (ferry.FACILITY, await ferry.facilities(_files()))):
            await publish(session, dataset, items, now_utc())
    past = ferry.past_months(to_seoul(now_utc()).date())[3]
    assert read(KEY).json()["data"]["latest_month"] == {"port": None, "route": None}
    _run(ports, fill)
    data = read(MARITIME_SOURCE + ":SEA10010").json()["data"]
    (route,) = data["routes"]
    assert route["recently_operated"] is True
    assert route["licensed_route_code"] == "L1" and [row["operating_route_code"] for row in route["services"]] == ["N1"]
    assert [(row["code"], row["operated_ratio"], row["weather_cancellations"]) for row in route["monthly"]] == [("L1", 0.9, 1)]
    assert [(row["code"], row["operated_ratio"], row["planned_sailings"]) for row in data["monthly"]] == [("D010", 0.8, 100)]
    assert data["latest_month"] == {"port": past, "route": past} and "passengers" not in str(data)
    assert [(row["name"], row["route_name"], row["reference_date"]) for row in data["facilities"]] == [("소청", "목포-흑산", "2026-05-01")]
    assert data["collected_at"]["routes"] and data["collected_at"]["port_monthly"] == data["collected_at"]["route_monthly"] is not None
    assert read(KEY).json()["data"]["routes"] == [] and read(MARITIME_SOURCE + ":SEA9").json()["code"] == "NOT_FOUND"


def _route(code, *ports):
    return dict(provider_id=f"{code}:N1", source="15157337", name=f"운항 {code}", operating_route_code="N1", licensed_route_code=code,
                licensed_route_name=f"면허 {code}", stops=[dict(order=order, port_code=port, port_name=port, stops_forward=True, stops_reverse=None)
                                                         for order, port in enumerate(ports, 1)])


def _month(scope, code, month, planned=10, operated=8, weather=1, **rest):
    return dict(provider_id=f"{scope}:{code}:{month}", source="x", scope=scope, code=code, month=month, planned_sailings=planned,
                operated_sailings=operated, operated_ratio=ferry.operated_ratio(planned, operated), weather_cancellations=weather, **rest)


def test_only_routes_with_recent_sailings_are_marked(ports):
    def routes():
        found = ports.get(f"{PATH}/{MARITIME_SOURCE}:SEA10010/supplement", headers=HEADERS).json()["data"]["routes"]
        return [(route["licensed_route_code"], route["recently_operated"]) for route in found]

    _publish(ports, ferry.STOPS, [_route("L1", "D010", "F000"), _route("L2", "D010", "F000"), _route("L3", "D010", "F000")])
    # 항로 통계를 받기 전에는 아무것도 모른다. 항구 통계만 있어도 같다.
    _publish(ports, ferry.MONTHLY, [_month("port", "D010", "202509")])
    assert routes() == [("L1", None), ("L2", None), ("L3", None)]
    # 통계에 없거나(L1) 운항이 0인(L2) 면허는 쉰다고 말하지 않고 비운다. 다니는 항로가 먼저다.
    _publish(ports, ferry.MONTHLY, [_month("route", "L2", "202612", operated=0), _month("route", "L3", "202612"), _month("route", "L3", "202611")])
    assert routes() == [("L3", True), ("L1", None), ("L2", None)]


def test_statistics_tell_when_they_were_really_received(ports):
    """이어 쓴 항구 통계는 오늘 받은 것처럼 보이지 않는다."""
    old, new = "2026-11-13T02:10:00+00:00", "2026-12-13T02:10:00+00:00"
    _publish(ports, ferry.STOPS, [_route("L1", "D010", "F000")])
    _publish(ports, ferry.MONTHLY, [_month("port", "D010", "202509", collected_at=old), _month("route", "L1", "202611", collected_at=new)])
    data = ports.get(f"{PATH}/{MARITIME_SOURCE}:SEA10010/supplement", headers=HEADERS).json()["data"]
    found = [data["collected_at"]["port_monthly"], data["monthly"][0]["collected_at"], data["collected_at"]["route_monthly"]]
    assert [value[:10] for value in found] == ["2026-11-13", "2026-11-13", "2026-12-13"]


def test_two_codes_of_one_port_become_one_row_a_month(ports, monkeypatch):
    """덕적도 진리는 기항지 코드가 둘이다."""
    monkeypatch.setattr(ferry_supplement, "port_codes", lambda *_: ("D059", "D015"))
    _publish(ports, ferry.STOPS, [_route("L1", "D059", "F000")])
    _publish(ports, ferry.MONTHLY, [
        _month("port", "D059", "202507", 10, 8, 1), _month("port", "D059", "202506", 10, 10, 2), _month("port", "D059", "202505"),
        _month("port", "D015", "202507", 30, 12, None), _month("port", "D015", "202506", 10, 5, 3), _month("port", "F000", "202507")])
    data = ports.get(f"{PATH}/{MARITIME_SOURCE}:SEA10010/supplement", headers=HEADERS).json()["data"]
    assert [(row["month"], row["code"], row["planned_sailings"], row["operated_sailings"], row["operated_ratio"], row["weather_cancellations"])
            for row in data["monthly"]] == [
        ("202507", "D015+D059", 40, 20, 0.5, None), ("202506", "D015+D059", 20, 15, 0.75, 5), ("202505", "D059", 10, 8, 0.8, 1)]


def test_an_empty_timetable_reads_nothing_more():
    import asyncio

    class NoReads:
        def __getattr__(self, name):
            raise AssertionError(name)

    async def notices(port_id):
        return (await ferry_supplement.annotate(NoReads(), MARITIME_SOURCE, port_id, "x", []))["notices"]
    assert asyncio.run(notices("SEA-NONE")) == []
    assert asyncio.run(notices(next(iter(ferry_supplement.SUPPORT_PORTS)))) == [ferry_supplement.SUPPORT_NOTICE]


def test_port_codes_are_plain_text():
    """저장된 JSON에서 코드를 글자로 찾는다. 한글이면 다르게 적혀 찾지 못한다."""
    from app.services.ferry_forecast import EXTRA_CODES

    assert all(code.isascii() for code in (*(link.komsa_code or "" for link in PORT_LINKS.values()), *(c for cs in EXTRA_CODES.values() for c in cs)))


def test_notice_ports_are_known_ports():
    assert set(ferry_supplement.SUPPORT_PORTS) <= set(PORT_LINKS)
    assert all(PORT_LINKS[key].port_name == name for key, name in ferry_supplement.SUPPORT_PORTS.items())


async def test_missing_approval_is_told_apart(client, monkeypatch):
    async def refuse(*_args):
        raise KricAuthError("x")

    monkeypatch.setattr(ferry, "route_stops", refuse)
    with pytest.raises(supplement_collection.ApplicationRequired):
        await supplement_collection.collect(client.app.state.session_factory, ferry.STOPS, "fixture", now_utc() - timedelta(0), {})
