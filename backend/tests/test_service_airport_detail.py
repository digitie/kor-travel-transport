"""공항 상세 service export: 출도착(공개 비행편 조회 재사용·single-flight·실패 보류)과 주차(현재·평소 대비·요일×시)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from krairport.exceptions import KrairportRateLimitError
from sqlalchemy import select

from app.core.time_utils import now_utc, to_seoul
from app.main import create_app
from app.models import Airport, ParkingLot, ParkingSnapshot
from app.schemas import ParkingOutlookLot, ParkingStatus
from app.services import export_airport_detail
from app.services.export_airport_detail import (
    COMPARISON_THRESHOLD_POINTS, FLIGHT_FAILURE_HOLD_SECONDS, FlightFetches, build_parking_page,
)
from app.services.flight_status import FlightStatusClient
from test_service_exports import HEADERS, LOOPBACK_CLIENT, TOKEN, _run

FLIGHTS = "/v1/service/exports/airports/{iata}/flights"
PARKING = "/v1/service/exports/airports/{iata}/parking"


@pytest.fixture
def detail_client(test_settings):
    test_settings.transport_service_export_token = TOKEN
    test_settings.trusted_hosts_csv = "testserver,127.0.0.1"
    with TestClient(create_app(test_settings), client=LOOPBACK_CLIENT) as client:
        yield client


def _problem(response, status, code):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == code
    return response


class CountingClient(FlightStatusClient):
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    async def fetch_status(self, airport_code, local_date):
        self.calls += 1
        raise self.error


# --- 출도착 -------------------------------------------------------------------------------------------------------


def test_flights_export_matches_public_status_and_filters_direction(detail_client):
    today = to_seoul(now_utc()).date().isoformat()
    response = detail_client.get(FLIGHTS.format(iata="gmp"), headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    public = detail_client.get("/v1/flights/status", params={"airport_code": "GMP", "local_date": today}).json()
    # 같은 계산·같은 캐시(공개 응답 generated_at = 이 응답의 근거 시각)·같은 item schema다.
    assert body["items"] == public["items"] and body["items"]
    assert body["airport_code"] == "GMP" and body["local_date"] == today and body["direction"] is None
    assert body["status"] == "sample" and body["source"] == public["source"]
    assert body["meta"]["source_status"] == "ok" and body["meta"]["item_count"] == len(body["items"])
    assert datetime.fromisoformat(body["meta"]["source_collected_at"]) == datetime.fromisoformat(public["generated_at"])
    departures = detail_client.get(FLIGHTS.format(iata="GMP"), headers=HEADERS, params={"direction": "departure"}).json()
    assert departures["items"] and {item["direction"] for item in departures["items"]} == {"departure"}
    assert departures["meta"]["item_count"] == len(departures["items"]) < len(body["items"])


def test_flights_export_etag_revalidates(detail_client):
    first = detail_client.get(FLIGHTS.format(iata="GMP"), headers=HEADERS)
    assert first.headers["cache-control"] == "private, no-cache" and first.headers["etag"].startswith('W/"')
    cached = detail_client.get(FLIGHTS.format(iata="GMP"), headers={**HEADERS, "If-None-Match": first.headers["etag"]})
    assert cached.status_code == 304 and not cached.content


def test_flights_export_unknown_and_unsupported_airports(detail_client, monkeypatch):
    body = _problem(detail_client.get(FLIGHTS.format(iata="ZZZ"), headers=HEADERS), 404, "AIRPORT_NOT_FOUND").json()
    assert body["detail"] == "운영 중인 국내 공항 IATA 코드가 아닙니다."
    assert detail_client.get(FLIGHTS.format(iata="GM1"), headers=HEADERS).status_code == 422
    monkeypatch.setattr(export_airport_detail, "get_airport_or_none",
                        lambda code: SimpleNamespace(active=True, provider="other"))
    _problem(detail_client.get(FLIGHTS.format(iata="GMP"), headers=HEADERS), 404, "AIRPORT_FLIGHTS_UNSUPPORTED")


def test_flights_export_accepts_only_today_plus_minus_one_day(detail_client):
    today = to_seoul(now_utc()).date()
    for offset in (-1, 1):
        day = (today + timedelta(days=offset)).isoformat()
        assert detail_client.get(FLIGHTS.format(iata="GMP"), headers=HEADERS,
                                 params={"local_date": day}).status_code == 200
    for offset in (-2, 2):
        day = (today + timedelta(days=offset)).isoformat()
        assert detail_client.get(FLIGHTS.format(iata="GMP"), headers=HEADERS,
                                 params={"local_date": day}).status_code == 422


def test_flights_provider_down_is_503_and_held_without_calling_again(detail_client):
    fake = CountingClient(httpx.ConnectError("down"))
    detail_client.app.state.flight_status_service.client = fake
    first = _problem(detail_client.get(FLIGHTS.format(iata="PUS"), headers=HEADERS), 503,
                     "FLIGHTS_UPSTREAM_UNAVAILABLE")
    assert 1 <= int(first.headers["retry-after"]) <= FLIGHT_FAILURE_HOLD_SECONDS
    assert "etag" not in first.headers
    again = _problem(detail_client.get(FLIGHTS.format(iata="PUS"), headers=HEADERS), 503,
                     "FLIGHTS_UPSTREAM_UNAVAILABLE")
    assert 1 <= int(again.headers["retry-after"]) <= FLIGHT_FAILURE_HOLD_SECONDS
    # 실패 보류 동안은 제공기관을 다시 부르지 않는다(공개 경로는 upstream_error를 캐시하지 않는다).
    assert fake.calls == 1
    # 다른 날짜·공항은 보류와 무관하다.
    detail_client.get(FLIGHTS.format(iata="CJU"), headers=HEADERS)
    assert fake.calls == 2


def test_flights_rate_limited_and_disabled_codes(detail_client):
    service = detail_client.app.state.flight_status_service
    service.client = CountingClient(KrairportRateLimitError("quota"))
    limited = _problem(detail_client.get(FLIGHTS.format(iata="CJU"), headers=HEADERS), 503, "FLIGHTS_RATE_LIMITED")
    # 보류는 공개 경로 캐시의 남은 시간이다(Retry-After가 없으면 upstream_rate_limit_backoff_seconds).
    assert 1 <= int(limited.headers["retry-after"]) <= service.settings.upstream_rate_limit_backoff_seconds
    assert service.client.calls == 1
    _problem(detail_client.get(FLIGHTS.format(iata="CJU"), headers=HEADERS), 503, "FLIGHTS_RATE_LIMITED")
    assert service.client.calls == 1
    service.settings.enable_flight_status_markers = False
    disabled = _problem(detail_client.get(FLIGHTS.format(iata="TAE"), headers=HEADERS), 503, "EXPORT_DISABLED")
    assert disabled.headers["retry-after"] == "3600"


def test_flight_fetches_single_flight_and_wait_limit(monkeypatch):
    """동시 요청은 한 조회를 기다리고, 대기 상한을 넘겨도 조회는 계속돼 다음 요청이 결과를 받는다."""
    async def scenario():
        gate = asyncio.Event()
        calls = []

        class Service:
            async def get_status(self, code, day):
                calls.append((code, day))
                await gate.wait()
                return {"status": "success", "items": [], "generated_at": now_utc(), "source": "x"}

        fetches, service, day = FlightFetches(), Service(), to_seoul(now_utc()).date()
        waiters = [asyncio.create_task(fetches.get(service, "GMP", day)) for _ in range(3)]
        await asyncio.sleep(0)
        gate.set()
        results = await asyncio.gather(*waiters)
        assert len(calls) == 1 and all(result["status"] == "success" for result in results)

        gate.clear()
        monkeypatch.setattr(export_airport_detail, "FLIGHT_WAIT_SECONDS", 0.01)
        with pytest.raises(Exception) as caught:
            await fetches.get(service, "PUS", day)
        assert caught.value.code == "FLIGHTS_UPSTREAM_UNAVAILABLE" and caught.value.retry_after == 15
        # 끊긴 대기는 조회를 취소하지 않는다. 같은 키의 다음 요청은 진행 중인 그 조회를 기다린다.
        monkeypatch.setattr(export_airport_detail, "FLIGHT_WAIT_SECONDS", 5)
        follower = asyncio.create_task(fetches.get(service, "PUS", day))
        await asyncio.sleep(0)
        gate.set()
        assert (await follower)["status"] == "success"
        assert [code for code, _ in calls] == ["GMP", "PUS"]

    asyncio.run(scenario())


def test_flights_export_requires_service_token_and_allowed_peer(detail_client):
    path = FLIGHTS.format(iata="GMP")
    assert detail_client.get(path).status_code == 404
    assert "code" not in detail_client.get(path).json()
    assert detail_client.get(path, headers={"X-Kor-Travel-Transport-Service-Token": "x" * 40}).status_code == 404
    remote = TestClient(detail_client.app, client=("192.168.1.50", 40000))
    assert remote.get(path, headers=HEADERS).status_code == 404


# --- 주차 ---------------------------------------------------------------------------------------------------------


def _freshen(client, code="GMP"):
    """샘플 관측은 반시간 격자라 최신 관측이 30분을 넘을 수 있다. 모든 주차장에 방금 관측 1행을 더한다."""
    async def seed(session):
        airport = await session.scalar(select(Airport).where(Airport.code == code))
        lots = (await session.scalars(select(ParkingLot).where(ParkingLot.airport_id == airport.id))).all()
        stamp = now_utc() - timedelta(minutes=1)
        for index, lot in enumerate(lots):
            total = lot.total_spaces_hint or 100
            available = total // (index + 2)
            session.add(ParkingSnapshot(airport_id=airport.id, parking_lot_id=lot.id, source="kac_parking",
                                        observed_at=stamp, collected_at=stamp, occupied_spaces=total - available,
                                        total_spaces=total, available_spaces=available))
    _run(client, seed)


def test_parking_export_matches_public_current_outlook_and_weekday_hour(detail_client):
    _freshen(detail_client)
    response = detail_client.get(PARKING.format(iata="gmp"), headers=HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    current = detail_client.get("/v1/parking/current", params={"airport_code": "GMP"}).json()["items"]
    assert [(lot["parking_lot_id"], lot["available_spaces"], lot["total_spaces"]) for lot in body["lots"]] == [
        (item["parking_lot_id"], item["available_spaces"], item["total_spaces"]) for item in current]
    assert body["airport_code"] == "GMP" and body["airport_name"] and body["meta"]["item_count"] == len(current)
    assert body["meta"]["source_status"] == "ok" and all(lot["fresh"] for lot in body["lots"])
    totals = body["totals"]
    assert totals["lot_count"] == len(current)
    assert totals["available_spaces"] == sum(item["available_spaces"] for item in current)
    assert totals["total_spaces"] == sum(item["total_spaces"] for item in current)
    # 샘플 이력은 7일이라 같은 요일·시 표본이 하루뿐이다 → 평소 비교는 insufficient(200).
    typical_now = body["typical_now"]
    assert typical_now["comparison"] == "insufficient" and typical_now["label"] is None
    assert typical_now["lot_count"] == 0 and typical_now["minimum_sample_days"] == 2
    local = to_seoul(now_utc())
    assert (typical_now["weekday"], typical_now["hour"]) in {(local.weekday(), local.hour),
                                                             ((local - timedelta(minutes=1)).weekday(),
                                                              (local - timedelta(minutes=1)).hour)}
    assert all(lot["comparison"] == "insufficient" for lot in body["lots"])


def test_parking_weekday_hour_matches_the_public_heatmap(detail_client):
    """요일×시 칸은 대시보드 히트맵(`by-weekday-hour`, 14일)과 같은 값이다(사전집계든 계산이든)."""
    body = detail_client.get(PARKING.format(iata="GMP"), headers=HEADERS).json()
    grid = detail_client.get("/v1/parking/analytics/by-weekday-hour", params={"airport_code": "GMP"}).json()
    assert body["weekday_hour"]["history_days"] == 14 and len(grid) == 7
    assert [row["weekday"] for row in body["weekday_hour"]["rows"]] == [row["weekday"] for row in grid]
    for row, public in zip(body["weekday_hour"]["rows"], grid, strict=True):
        assert row["average_available_spaces"] == [bucket["average_available_spaces"] for bucket in public["hourly_buckets"]]
        assert len(row["average_available_spaces"]) == 24 and row["observations"] == public["observations"]


def test_parking_export_compares_with_the_same_weekday_hour(detail_client):
    """같은 요일·시 표본이 2일 이상이면 평소 값이 생기고 공개 outlook과 같은 평균이다."""
    async def seed(session):
        airport = await session.scalar(select(Airport).where(Airport.code == "GMP"))
        lots = (await session.scalars(select(ParkingLot).where(ParkingLot.airport_id == airport.id))).all()
        local = to_seoul(now_utc())
        for weeks in (2, 3):
            observed = local.replace(minute=5, second=0, microsecond=0) - timedelta(days=7 * weeks)
            for lot in lots:
                total = lot.total_spaces_hint or 100
                session.add(ParkingSnapshot(airport_id=airport.id, parking_lot_id=lot.id, source="kac_parking",
                                            observed_at=observed.astimezone(timezone.utc),
                                            collected_at=observed.astimezone(timezone.utc),
                                            occupied_spaces=0, total_spaces=total, available_spaces=total))
    _run(detail_client, seed)
    _freshen(detail_client)
    body = detail_client.get(PARKING.format(iata="GMP"), headers=HEADERS).json()
    outlook = {item["parking_lot_id"]: item for item in detail_client.get(
        "/v1/parking/outlook", params={"airport_code": "GMP"}).json()["items"]}
    typical_now = body["typical_now"]
    assert typical_now["lot_count"] == len(body["lots"]) and typical_now["comparison"] != "insufficient"
    assert typical_now["label"] in {"평소보다 붐빔", "평소와 비슷", "평소보다 여유"}
    assert typical_now["difference_points"] == round(
        typical_now["occupancy_ratio"] - typical_now["typical_occupancy_ratio"], 1)
    for lot in body["lots"]:
        typical, public = lot["typical"], outlook[lot["parking_lot_id"]]
        assert typical["sample_days"] == public["sample_days"] >= 2
        assert typical["average_available_spaces"] == public["average_available_spaces"]
        assert typical["capacity"] == public["maximum_capacity"]
        assert lot["comparison"] in {"busier", "usual", "quieter"}


def _status(lot_id, available, total, observed_at):
    return ParkingStatus(airport_code="TST", airport_name="시험", parking_lot_id=lot_id, parking_lot_name=f"P{lot_id}",
                         observed_at=observed_at, collected_at=observed_at, occupied_spaces=total - available,
                         total_spaces=total, available_spaces=available, status_level="stable")


def _outlook(lot_id, average, capacity, sample_days=3):
    return ParkingOutlookLot(parking_lot_id=lot_id, parking_lot_name=f"P{lot_id}", sample_days=sample_days,
                             observations=sample_days * 6, average_available_spaces=average,
                             minimum_available_spaces=0, maximum_available_spaces=capacity, full_days=0,
                             full_day_ratio=0.0, minimum_capacity=capacity, maximum_capacity=capacity,
                             latest_observed_at=datetime(2026, 12, 1, tzinfo=timezone.utc))


@pytest.mark.parametrize(("available", "expected", "label"), [
    (20, "busier", "평소보다 붐빔"),     # 지금 80% vs 평소 50% → +30%p
    (45, "usual", "평소와 비슷"),        # 55% vs 50% → +5%p
    (90, "quieter", "평소보다 여유"),    # 10% vs 50% → −40%p
])
def test_parking_comparison_thresholds(available, expected, label):
    now = datetime(2026, 12, 2, 3, tzinfo=timezone.utc)
    airport = SimpleNamespace(code="TST", name_ko="시험")
    stale = now - timedelta(hours=2)
    page = build_parking_page(
        airport, [_status(1, available, 100, now - timedelta(minutes=5)), _status(2, 0, 50, stale),
                  _status(3, 10, 100, now)],
        [_outlook(1, 50, 100), _outlook(2, 50, 50), _outlook(3, 10, 100, sample_days=1)], 2, 12, [], now)
    lots = {lot.parking_lot_id: lot for lot in page.lots}
    assert lots[1].comparison == expected and lots[1].typical.occupancy_ratio == 50.0
    # 30분 넘은 관측·표본 1일은 비교하지 않는다. 합계는 신선한 관측만이다.
    assert lots[2].fresh is False and lots[2].comparison == "insufficient"
    assert lots[3].comparison == "insufficient" and lots[3].typical.sample_days == 1
    assert page.typical_now.lot_count == 1 and page.typical_now.comparison == expected
    assert page.typical_now.label == label and page.typical_now.threshold_points == COMPARISON_THRESHOLD_POINTS
    assert page.totals.lot_count == 2 and page.totals.total_spaces == 200
    assert page.totals.available_spaces == available + 10
    assert page.meta.source_status == "ok" and page.meta.item_count == 3


def test_parking_page_is_stale_when_no_lot_is_current():
    now = datetime(2026, 12, 2, 3, tzinfo=timezone.utc)
    page = build_parking_page(SimpleNamespace(code="TST", name_ko="시험"),
                              [_status(1, 10, 100, now - timedelta(hours=3))], [_outlook(1, 50, 100)], 2, 12, [], now)
    assert page.meta.source_status == "stale" and page.totals.lot_count == 0
    assert page.totals.available_spaces is None and page.totals.occupancy_ratio is None
    assert page.typical_now.comparison == "insufficient" and page.typical_now.lot_count == 0


def test_parking_export_unknown_and_airport_without_parking(detail_client):
    _problem(detail_client.get(PARKING.format(iata="ZZZ"), headers=HEADERS), 404, "AIRPORT_NOT_FOUND")
    # 운영 중인 공항이지만 주차 관측이 없다(`/airports` export의 has_parking_data=false).
    airports = {item["code"]: item for item in detail_client.get(
        "/v1/service/exports/airports", headers=HEADERS).json()["items"]}
    assert airports["YNY"]["has_parking_data"] is False
    body = _problem(detail_client.get(PARKING.format(iata="YNY"), headers=HEADERS), 404, "AIRPORT_NO_PARKING_DATA").json()
    assert "has_parking_data=false" in body["detail"]
    assert detail_client.get(PARKING.format(iata="YNY"), headers=HEADERS).headers["cache-control"] == "private, no-cache"

    async def lot_without_snapshots(session):
        stamp = now_utc()
        airport = Airport(code="YNY", name_ko="양양국제공항", source="test", created_at=stamp, updated_at=stamp)
        session.add(airport)
        await session.flush()
        session.add(ParkingLot(airport_id=airport.id, source_lot_id="P1", name="P1", is_active=True,
                               created_at=stamp, updated_at=stamp))
    _run(detail_client, lot_without_snapshots)
    _problem(detail_client.get(PARKING.format(iata="YNY"), headers=HEADERS), 404, "AIRPORT_NO_PARKING_DATA")


def test_parking_export_etag_gzip_and_auth(detail_client):
    path = PARKING.format(iata="GMP")
    first = detail_client.get(path, headers=HEADERS)
    assert first.headers["etag"].startswith('W/"') and first.headers["cache-control"] == "private, no-cache"
    assert detail_client.get(path, headers={**HEADERS, "If-None-Match": first.headers["etag"]}).status_code == 304
    zipped = detail_client.get(path, headers={**HEADERS, "Accept-Encoding": "gzip"})
    assert zipped.headers["content-encoding"] == "gzip" and zipped.json()["lots"] == first.json()["lots"]
    assert detail_client.get(path).status_code == 404
    remote = TestClient(detail_client.app, client=("192.168.1.50", 40000))
    assert remote.get(path, headers=HEADERS).status_code == 404


def test_parking_export_marks_old_observations_stale(detail_client, monkeypatch):
    fresh = detail_client.get(PARKING.format(iata="GMP"), headers=HEADERS)
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    monkeypatch.setattr(export_airport_detail, "now_utc", lambda: later)
    stale = detail_client.get(PARKING.format(iata="GMP"), headers={**HEADERS, "If-None-Match": fresh.headers["etag"]})
    assert stale.status_code == 200
    body = stale.json()
    assert body["meta"]["source_status"] == "stale" and body["totals"]["lot_count"] == 0
    assert all(lot["fresh"] is False for lot in body["lots"])
    assert body["typical_now"]["comparison"] == "insufficient"
    assert to_seoul(later).astimezone(ZoneInfo("Asia/Seoul")).hour == body["typical_now"]["hour"]
