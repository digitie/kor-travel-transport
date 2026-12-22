"""90일 미관측 주유소: 수집이 비었거나 일부만 된 날은 세지 않고, 판정할 수 없으면 숨길 근거를 주지 않는다."""

import json
from datetime import timedelta

import pytest
from test_service_exports import HEADERS, OPINET_SOURCE, _run, _seed_fuel_station, _set_state, export_client  # noqa: F401
from test_service_transport import FUEL, KEY

from app.core.time_utils import now_utc
from app.models import FuelStation, RawApiResponse
from app.services.fuel_unobserved import MASS_LIMIT

FULL, PARTIAL = 11_800, 5_800
PATH = FUEL + "/unobserved"


def _station(number, seen_at, *, sigungu="110"):
    key = f"B{number:07d}"
    return FuelStation(
        source=OPINET_SOURCE, identity_key=f"station:{key}", source_station_id=key, name=key, query_level="sigungu",
        sido_value="11", sido_name="서울", sigungu_value=sigungu, sigungu_name="종로", source_kinds=["station"],
        first_seen_at=seen_at, last_seen_at=seen_at,
    )


def _seed(client, *, gone_days, counts, extra=(), seen_now=None):
    """`counts[n]`은 n일 전 하루의 수집 건수들. 마지막 관측은 `gone_days`일 전이다."""
    now = now_utc()

    async def seed(session):
        await _seed_fuel_station(session, seen_at=now - timedelta(days=gone_days))
        for age, day in counts.items():
            for count in day:
                at = now - timedelta(days=age)
                session.add(RawApiResponse(
                    source=OPINET_SOURCE, endpoint="opinet", status_code=200, parse_status="received", received_at=at,
                    body_text=json.dumps({"collected_at": at.isoformat(), "region_count": 1, "station_count": count}),
                ))
        session.add(_station(1, now if seen_now is None else seen_now))
        session.add_all(row(now) for row in extra)
        await _set_state(session, OPINET_SOURCE, last_success_at=now)

    _run(client, seed)


def _get(client):
    response = client.get(PATH, headers=HEADERS)
    assert response.status_code == 200
    return response.json()["data"]


def test_only_more_than_ninety_full_days_count(export_client):  # noqa: F811
    assert export_client.get(PATH).status_code == 404
    _seed(export_client, gone_days=91, counts={age: [FULL] for age in range(120)})
    data = _get(export_client)
    assert data["evaluation"]["status"] == "ok" and data["evaluation"]["reason"] is None
    assert data["evaluation"]["threshold_days"] == 90
    (item,) = data["items"]
    assert (item["feature_id"], item["natural_key"]) == (KEY, "A0000001")
    assert (item["status"], item["reason"]) == ("check_required", None)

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
    assert [item["status"] for item in _get(export_client)["items"]] == ["check_required"]


@pytest.mark.parametrize(("counts", "reason"), [
    ({}, "no_collection"),
    ({age: [FULL] for age in range(4, 150)}, "collection_stale"),
    ({age: [PARTIAL] if age < 5 else [FULL] for age in range(150)}, "collection_stale"),
    ({age: [FULL] for age in range(90)}, "insufficient_history"),
])
def test_unknown_when_collection_cannot_support_a_judgement(export_client, counts, reason):  # noqa: F811
    _seed(export_client, gone_days=120, counts=counts)
    data = _get(export_client)
    assert (data["evaluation"]["status"], data["evaluation"]["reason"], data["items"]) == ("unknown", reason, [])


def test_region_without_current_stations_is_unknown(export_client):  # noqa: F811
    _seed(export_client, gone_days=100, counts={age: [FULL] for age in range(150)},
          extra=[lambda now: _station(2, now - timedelta(days=100, minutes=1), sigungu="999")])
    assert {item["natural_key"]: (item["status"], item["reason"]) for item in _get(export_client)["items"]} == {
        "A0000001": ("check_required", None), "B0000002": ("unknown", "region_not_collected"),
    }


def test_stations_vanishing_together_are_unknown(export_client):  # noqa: F811
    _seed(export_client, gone_days=110, counts={age: [FULL] for age in range(150)}, extra=[
        lambda now, n=n: _station(n, now - timedelta(days=100)) for n in range(2, MASS_LIMIT + 3)])
    items = _get(export_client)["items"]
    assert len(items) == MASS_LIMIT + 2
    assert {item["reason"] for item in items if item["natural_key"] != "A0000001"} == {"mass_disappearance"}
    assert next(item for item in items if item["natural_key"] == "A0000001")["status"] == "check_required"
