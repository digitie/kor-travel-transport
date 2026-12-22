"""90일 미관측 주유소: 수집이 비었거나 일부만 된 날은 세지 않고, 판정할 수 없으면 숨길 근거를 주지 않는다."""

import json
from datetime import datetime, time, timedelta

import pytest
from test_service_exports import HEADERS, OPINET_SOURCE, _run, _seed_fuel_station, _set_state, export_client  # noqa: F401
from test_service_transport import FUEL, KEY
from test_transport_collection import FakeTransportProvider, build_settings

from app.core.time_utils import now_utc, serialize_utc
from app.models import FuelStation, RawApiResponse
from app.services.fuel_unobserved import KST, MASS_LIMIT, _collections, unobserved_stations
from app.services.transport_collection import TransportCollectionService

FULL, PARTIAL = 11_800, 5_800
PATH = FUEL + "/unobserved"
#: 날짜 경계를 확인하는 시험의 고정된 지금(KST 정오).
NOW = datetime(2027, 3, 1, 12, tzinfo=KST)


def _station(number, seen_at, *, sigungu="110", kinds=("station",)):
    key = f"B{number:07d}"
    return FuelStation(
        source=OPINET_SOURCE, identity_key=f"station:{key}", source_station_id=key, name=key, query_level="sigungu",
        sido_value="11", sido_name="서울", sigungu_value=sigungu, sigungu_name="종로", source_kinds=list(kinds),
        first_seen_at=seen_at, last_seen_at=seen_at,
    )


def _run_row(at, count, *, source=OPINET_SOURCE, status_code=200):
    return RawApiResponse(
        source=source, endpoint="opinet", status_code=status_code, parse_status="received", received_at=at,
        body_text=json.dumps({"collected_at": at.isoformat(), "region_count": 1, "station_count": count}),
    )


def _judge(client, runs, stations=()):
    """고정된 `NOW`로 판정한다. 지금 보이는 주유소 한 곳은 늘 있다."""
    async def judge(session):
        session.add_all([*runs, _station(9999, NOW), *stations])
        await session.flush()
        return await unobserved_stations(session, now=NOW)

    return _run(client, judge)


def _daily(days, count=FULL):
    return [_run_row(NOW - timedelta(days=age), count) for age in range(days)]


def _keys(rows):
    return [row["natural_key"] for row in rows]


def _seed(client, *, gone_days, counts, extra=(), seen_now=None):
    """`counts[n]`은 n일 전 하루의 수집 건수들. 마지막 관측은 `gone_days`일 전이다."""
    now = now_utc()

    async def seed(session):
        await _seed_fuel_station(session, seen_at=now - timedelta(days=gone_days))
        for age, day in counts.items():
            for count in day:
                at = now - timedelta(days=age)
                session.add(_run_row(at, count))
        session.add(_station(1, now if seen_now is None else seen_now))
        session.add_all(row(now) for row in extra)
        await _set_state(session, OPINET_SOURCE, last_success_at=now)

    _run(client, seed)
    return now


def _get(client):
    response = client.get(PATH, headers=HEADERS)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    data = response.json()["data"]
    assert data["evaluation"]["item_count"] == len(data["items"])
    assert data["evaluation"]["undetermined_count"] == len(data["undetermined"])
    return data


def test_only_more_than_ninety_full_days_count(export_client):  # noqa: F811
    assert export_client.get(PATH).status_code == 404
    now = _seed(export_client, gone_days=91, counts={age: [FULL] for age in range(120)})
    data = _get(export_client)
    assert data["evaluation"]["status"] == "ok" and data["evaluation"]["reason"] is None
    assert data["evaluation"]["threshold_days"] == 90
    (item,) = data["items"]
    assert item.keys() == {"feature_id", "natural_key", "name", "last_seen_at"} and data["undetermined"] == []
    assert (item["feature_id"], item["natural_key"]) == (KEY, "A0000001")
    assert datetime.fromisoformat(item["last_seen_at"]) == now - timedelta(days=91)

    # 다시 관측되면 저절로 풀린다.
    async def seen(session):
        station = await session.get(FuelStation, 1)
        station.last_seen_at = now_utc()

    _run(export_client, seen)
    assert _get(export_client)["items"] == []


@pytest.mark.parametrize("skipped", [[], [PARTIAL], [PARTIAL, PARTIAL]])
def test_missing_and_partial_days_do_not_count(export_client, skipped):  # noqa: F811
    """100일 전에 사라졌어도 그 사이 20일이 비었거나 일부만 모였으면 80일로 센다."""
    counts = {age: skipped if 10 <= age < 30 else [FULL] for age in range(150)}
    _seed(export_client, gone_days=100, counts=counts)
    data = _get(export_client)
    assert data["evaluation"]["status"] == "ok" and data["items"] == []


def test_partial_run_does_not_spoil_a_full_day(export_client):  # noqa: F811
    _seed(export_client, gone_days=91, counts={age: [PARTIAL, FULL] for age in range(120)})
    assert [item["natural_key"] for item in _get(export_client)["items"]] == ["A0000001"]


def test_last_full_collection_skips_a_newer_partial_run(export_client):  # noqa: F811
    now = _seed(export_client, gone_days=100, counts={age: [FULL] if age else [PARTIAL] for age in range(150)})
    assert datetime.fromisoformat(_get(export_client)["evaluation"]["last_full_collection_at"]) == now - timedelta(days=1)


def test_more_than_a_thousand_stations_are_all_returned(export_client):  # noqa: F811
    """목록에는 페이지가 없다. 조회에 상한이 생기면 빠진 곳을 정상으로 오해한다."""
    gone = [lambda now, n=n: _station(n, now - timedelta(days=100 + n % 60)) for n in range(2, 1102)]
    mass = [lambda now, n=n: _station(n, now - timedelta(days=170)) for n in range(2001, 3101)]
    _seed(export_client, gone_days=180, counts={age: [FULL] for age in range(150)}, extra=gone + mass)
    evaluation = _get(export_client)["evaluation"]
    assert (evaluation["item_count"], evaluation["undetermined_count"]) == (1101, 1100)


@pytest.mark.parametrize(("counts", "reason"), [
    ({}, "no_collection"),
    ({age: [FULL] for age in range(4, 150)}, "collection_stale"),
    ({age: [PARTIAL] if age < 5 else [FULL] for age in range(150)}, "collection_stale"),
    ({age: [FULL] for age in range(90)}, "insufficient_history"),
])
def test_unknown_when_collection_cannot_support_a_judgement(export_client, counts, reason):  # noqa: F811
    _seed(export_client, gone_days=120, counts=counts)
    data = _get(export_client)
    assert (data["evaluation"]["status"], data["evaluation"]["reason"]) == ("unknown", reason)
    assert data["items"] == data["undetermined"] == []


def test_region_without_current_stations_is_undetermined(export_client):  # noqa: F811
    _seed(export_client, gone_days=100, counts={age: [FULL] for age in range(150)},
          extra=[lambda now: _station(2, now - timedelta(days=100, minutes=1), sigungu="999")])
    data = _get(export_client)
    assert [item["natural_key"] for item in data["items"]] == ["A0000001"]
    assert [(item["natural_key"], item["reason"]) for item in data["undetermined"]] == [("B0000002", "region_not_collected")]


def test_stations_vanishing_together_are_undetermined(export_client):  # noqa: F811
    _seed(export_client, gone_days=110, counts={age: [FULL] for age in range(150)}, extra=[
        lambda now, n=n: _station(n, now - timedelta(days=100)) for n in range(2, MASS_LIMIT + 3)])
    data = _get(export_client)
    assert [item["natural_key"] for item in data["items"]] == ["A0000001"]
    assert len(data["undetermined"]) == MASS_LIMIT + 1
    assert {item["reason"] for item in data["undetermined"]} == {"mass_disappearance"}


def test_one_empty_tab_does_not_mark_open_stations(export_client):  # noqa: F811
    """한 시군구의 주유소 탭만 95일 비면 LPG는 계속 보인다. 영업 중인 96곳을 숨기면 안 된다."""
    at = NOW - timedelta(days=95)
    data = _judge(export_client, _daily(150), [
        *(_station(n, at, sigungu="650") for n in range(96)),
        _station(200, NOW, sigungu="650", kinds=["lpg"]),
        _station(300, at - timedelta(days=1)),
    ])
    assert _keys(data["items"]) == ["B0000300"]
    assert len(data["undetermined"]) == 96 and {row["reason"] for row in data["undetermined"]} == {"region_not_collected"}


@pytest.mark.parametrize(("kinds", "current", "found"), [
    (["station"], ["lpg"], False), (["lpg"], ["station"], False), (["station", "lpg"], ["station"], False),
    ([], ["station", "lpg"], False), (["station", "lpg"], ["station", "lpg"], True), (["lpg"], ["station", "lpg"], True),
])
def test_every_tab_of_a_station_must_be_collected(export_client, kinds, current, found):  # noqa: F811
    data = _judge(export_client, _daily(150), [
        _station(1, NOW - timedelta(days=100), sigungu="650", kinds=kinds), _station(2, NOW, sigungu="650", kinds=current)])
    assert (_keys(data["items"]), _keys(data["undetermined"])) == ((["B0000001"], []) if found else ([], ["B0000001"]))


@pytest.mark.parametrize("sizes", [(90, 90), (MASS_LIMIT, 1)])
def test_a_disappearance_split_over_runs_of_one_day_is_undetermined(export_client, sizes):  # noqa: F811
    first, second = (datetime.combine(NOW.date() - timedelta(days=100), time(hour), KST) for hour in (1, 17))
    data = _judge(export_client, _daily(150), [
        *(_station(n, first if n < sizes[0] else second) for n in range(sum(sizes))),
        *(_station(1000 + n, first - timedelta(days=1)) for n in range(MASS_LIMIT)),
    ])
    assert _keys(data["items"]) == [f"B{1000 + n:07d}" for n in range(MASS_LIMIT)]
    assert len(data["undetermined"]) == sum(sizes) and {row["reason"] for row in data["undetermined"]} == {"mass_disappearance"}


def test_several_full_runs_in_a_day_count_once(export_client):  # noqa: F811
    runs = [_run_row(NOW - timedelta(days=age, hours=hour), FULL) for age in range(90) for hour in (0, 4, 8)]
    assert _judge(export_client, runs)["evaluation"]["reason"] == "insufficient_history"


def test_ninety_days_is_not_more_than_ninety(export_client):  # noqa: F811
    data = _judge(export_client, _daily(150), [_station(n, NOW - timedelta(days=n)) for n in (89, 90, 91)])
    assert _keys(data["items"]) == ["B0000091"]


@pytest.mark.parametrize(("days", "reason"), [(90, "insufficient_history"), (91, None)])
def test_days_are_split_at_korean_midnight(export_client, days, reason):  # noqa: F811
    """UTC로 나누면 0시 30분 수집이 전날로 가서 하루가 더 생기고, 첫날 0시 30분에 본 주유소까지 대상이 된다."""
    dates = [NOW.date() - timedelta(days=age) for age in range(1, days + 1)]
    data = _judge(export_client, [
        _run_row(datetime.combine(day, time(hour, 30), KST), FULL) for day in dates for hour in (0, 23)
    ], [
        _station(1, datetime.combine(dates[-1], time(0, 30), KST)),
        _station(2, datetime.combine(dates[-1] - timedelta(days=1), time(23, 30), KST)),
    ])
    assert data["evaluation"]["reason"] == reason
    assert _keys(data["items"]) == ([] if reason else ["B0000002"])


@pytest.mark.parametrize(("count", "reason"), [(9_500, None), (9_499, "collection_stale")])
def test_full_means_ninety_five_percent_of_the_largest(export_client, count, reason):  # noqa: F811
    runs = [_run_row(NOW - timedelta(days=age), count if age < 10 else 10_000) for age in range(150)]
    assert _judge(export_client, runs)["evaluation"]["reason"] == reason


@pytest.mark.parametrize(("age", "row", "reason"), [
    (199, {}, "collection_stale"), (201, {}, None), (1, {"source": "other"}, None), (1, {"status_code": 500}, None),
])
def test_only_successful_opinet_runs_of_two_hundred_days_set_the_floor(export_client, age, row, reason):  # noqa: F811
    """하한을 두 배로 올릴 기록을 하나 넣는다. 창 안의 오피넷 성공 기록일 때만 나머지가 "일부만"이 된다."""
    data = _judge(export_client, [*_daily(150), _run_row(NOW - timedelta(days=age), FULL * 2, **row)])
    assert data["evaluation"]["reason"] == reason


def test_two_hundred_partial_days_leave_only_the_region_check(export_client):  # noqa: F811
    data = _judge(export_client, _daily(210, PARTIAL), [
        _station(1, NOW - timedelta(days=205), sigungu="650"), _station(2, NOW - timedelta(days=206))])
    assert data["evaluation"]["status"] == "ok"
    assert (_keys(data["items"]), _keys(data["undetermined"])) == (["B0000002"], ["B0000001"])


def test_collector_leaves_the_counts_the_judgement_reads(export_client, tmp_path):  # noqa: F811
    provider = FakeTransportProvider()

    async def collect(session):
        result = await TransportCollectionService(build_settings(tmp_path), provider).collect(session, scope="fuel", trigger="test")
        assert result["status"] == "success"
        return await _collections(session, now_utc())

    assert _run(export_client, collect) == [(serialize_utc(provider.observed_at), 1)]
