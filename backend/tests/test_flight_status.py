from __future__ import annotations

import asyncio
from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from krairport import Flight
from krairport.exceptions import KrairportParseError, KrairportRateLimitError

from app.core.config import Settings
from app.services.flight_status import (
    FixtureFlightStatusClient,
    FlightSourceResponse,
    FlightStatusService,
    KrairportFlightStatusClient,
    PUBLIC_REQUEST_MAX_RETRY_AFTER_SECONDS,
    PUBLIC_REQUEST_RETRIES,
)


def _mock_krairport_client(**method_results: object) -> AsyncMock:
    """Build a mock standing in for `async with KrairportClient(...) as client`."""

    client = AsyncMock()
    for name, result in method_results.items():
        method = getattr(client, name)
        if isinstance(result, Exception):
            method.side_effect = result
        else:
            method.return_value = result

    context_manager = AsyncMock()
    context_manager.__aenter__.return_value = client
    context_manager.__aexit__.return_value = False
    return context_manager


def _flight(**overrides: object) -> Flight:
    values: dict[str, object] = dict(
        provider="kac", airport_code="PUS", direction="departure", flight_id="BX8804",
        scheduled_at=datetime.fromisoformat("2026-05-17T09:10:00+09:00"),
        estimated_at=datetime.fromisoformat("2026-05-17T09:15:00+09:00"),
        departure_airport_name="김해", arrival_airport_name="김포", airline_name="에어부산",
        flight_unique_id=None, airline_code=None, departure_airport_code="PUS", arrival_airport_code="GMP",
        status_korean="출발", status_english=None, terminal=None, gate=None, codeshare=None, line_type="국내",
    )
    values.update(overrides)
    return Flight(**values)


class _FlakyFlightStatusClient:
    def __init__(self) -> None:
        self.calls = 0

    async def fetch_status(self, airport_code: str, local_date: date) -> FlightSourceResponse:
        self.calls += 1
        if self.calls == 1:
            request = httpx.Request("GET", "https://apis.data.go.kr/B551178/flight-status/depart?serviceKey=secret-key")
            response = httpx.Response(400, request=request, text='{"message":"bad condition"}')
            raise httpx.HTTPStatusError(
                "Client error '400 Bad Request' for url "
                "'https://apis.data.go.kr/B551178/flight-status/depart?serviceKey=secret-key&pageNo=1'",
                request=request,
                response=response,
            )
        return FlightSourceResponse(source="kac_flight_status_gateway", flights=(_flight(),))


def test_flight_status_does_not_cache_or_leak_upstream_http_errors() -> None:
    service = FlightStatusService(
        Settings(
            data_go_kr_service_key=None,
            use_sample_client_when_no_key=False,
            flight_status_cache_seconds=300,
        )
    )
    flaky_client = _FlakyFlightStatusClient()
    service.client = flaky_client

    async def fetch_twice() -> tuple[dict, dict, dict]:
        first = await service.get_status("PUS", date(2026, 5, 17))
        second = await service.get_status("PUS", date(2026, 5, 17))
        third = await service.get_status("PUS", date(2026, 5, 17))
        return first, second, third

    first_payload, second_payload, third_payload = asyncio.run(fetch_twice())

    assert first_payload["status"] == "upstream_error"
    assert "secret-key" not in (first_payload["error_message"] or "")
    assert "serviceKey=" not in (first_payload["error_message"] or "")
    assert second_payload["status"] == "success"
    assert len(second_payload["items"]) == 1
    assert third_payload == second_payload
    assert flaky_client.calls == 2


class _RaisingFlightStatusClient:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    async def fetch_status(self, airport_code: str, local_date: date) -> FlightSourceResponse:
        self.calls += 1
        raise self.error


def test_flight_status_caches_rate_limited_response_for_the_backoff_window() -> None:
    service = FlightStatusService(
        Settings(
            data_go_kr_service_key=None,
            use_sample_client_when_no_key=False,
            flight_status_cache_seconds=300,
            upstream_rate_limit_backoff_seconds=3600,
        )
    )
    rate_limited_client = _RaisingFlightStatusClient(
        KrairportRateLimitError("LIMITED NUMBER OF SERVICE REQUESTS EXCEEDS ERROR.")
    )
    service.client = rate_limited_client

    async def fetch_twice() -> tuple[dict, dict]:
        first = await service.get_status("PUS", date(2026, 5, 17))
        second = await service.get_status("PUS", date(2026, 5, 17))
        return first, second

    first_payload, second_payload = asyncio.run(fetch_twice())

    assert first_payload["status"] == "rate_limited"
    assert second_payload == first_payload
    # Cached under the longer backoff window -- the second call must not
    # re-trigger another upstream request.
    assert rate_limited_client.calls == 1


def test_library_schema_drift_is_an_uncached_upstream_error() -> None:
    """라이브러리의 응답 구조 이탈은 오늘의 제공기관 실패처럼 upstream_error로 기록하고 캐시하지 않는다."""
    service = FlightStatusService(Settings(data_go_kr_service_key=None, use_sample_client_when_no_key=False))
    drifting = _RaisingFlightStatusClient(KrairportParseError("IIAC 출도착 페이지 메타데이터가 올바르지 않습니다."))
    service.client = drifting

    async def fetch_twice() -> tuple[dict, dict]:
        return await service.get_status("ICN", date(2026, 12, 2)), await service.get_status("ICN", date(2026, 12, 2))

    first, second = asyncio.run(fetch_twice())
    assert first["status"] == second["status"] == "upstream_error"
    assert first["items"] == []
    assert first["error_message"] == "비행편 API 응답을 읽지 못했습니다: IIAC 출도착 페이지 메타데이터가 올바르지 않습니다."
    assert drifting.calls == 2


@pytest.mark.parametrize(("airport", "source", "retries"), [
    ("GMP", "kac_flight_status_gateway", {"retries": 0}),
    ("icn", "incheon_flight_status",
     {"retries": PUBLIC_REQUEST_RETRIES, "max_retry_after": PUBLIC_REQUEST_MAX_RETRY_AFTER_SECONDS}),
])
def test_krairport_client_reads_the_whole_day_through_the_library(airport, source, retries) -> None:
    settings = Settings(data_go_kr_service_key="test-key")
    flights = [_flight(airport_code=airport.upper())]
    mock_client = _mock_krairport_client(flight_status=flights)

    with patch("app.services.flight_status.KrairportClient", return_value=mock_client) as factory:
        response = asyncio.run(KrairportFlightStatusClient(settings).fetch_status(airport, date(2026, 5, 9)))

    assert response == FlightSourceResponse(source=source, flights=tuple(flights))
    for name, value in retries.items():
        assert factory.call_args.kwargs[name] == value
    assert ("max_retry_after" in factory.call_args.kwargs) == ("max_retry_after" in retries)
    mock_client.__aenter__.return_value.flight_status.assert_awaited_once_with(
        airport_code=airport.upper(), searchday=date(2026, 5, 9), max_pages=20,
    )


def test_kac_gateway_flight_becomes_a_marker() -> None:
    service = FlightStatusService(Settings(data_go_kr_service_key="test-key"))
    service.client = AsyncMock()
    service.client.fetch_status.return_value = FlightSourceResponse(
        source="kac_flight_status_gateway",
        flights=(_flight(airport_code="GMP", flight_id="KE1101", departure_airport_code="GMP",
                         arrival_airport_code="CJU", departure_airport_name="김포", arrival_airport_name="제주",
                         scheduled_at=datetime.fromisoformat("2026-05-09T08:30:00+09:00"),
                         estimated_at=datetime.fromisoformat("2026-05-09T08:40:00+09:00")),),
    )
    payload = asyncio.run(service.get_status("GMP", date(2026, 5, 9)))
    assert payload["status"] == "success"
    item = payload["items"][0]
    assert item["flight_number"] == "KE1101"
    assert item["codeshare_flight_numbers"] == ["KE1101"]
    assert (item["origin_airport"], item["destination_airport"]) == ("김포", "제주")
    assert item["marker_at"].isoformat() == "2026-05-08T23:40:00+00:00"
    assert item["status"] == "출발" and item["line_type"] == "국내"


def test_gateway_groups_explicit_codeshares_without_merging_unrelated_flights() -> None:
    base = dict(provider="kac", airport_code="GMP", direction="departure",
        scheduled_at=datetime.fromisoformat("2026-05-09T08:30:00+09:00"),
        estimated_at=None, departure_airport_name="김포", arrival_airport_name="제주",
        flight_unique_id=None, airline_code=None, airline_name=None,
        departure_airport_code="GMP", arrival_airport_code="CJU",
        status_korean=None, status_english=None, terminal=None, gate=None, codeshare=None)
    flights = [Flight(**base, flight_id="KE123", master_flight_id="KE123"),
        Flight(**{**base, "estimated_at": datetime.fromisoformat("2026-05-09T08:45:00+09:00")},
            flight_id="DL9123", master_flight_id="KE123"),
        Flight(**base, flight_id="7C123"),
        Flight(**{**base, "direction": "arrival"}, flight_id="KE123", master_flight_id="KE123"),
        Flight(**{**base, "scheduled_at": datetime.fromisoformat("2026-05-10T08:30:00+09:00")},
            flight_id="KE123", master_flight_id="KE123")]
    service = FlightStatusService(Settings(data_go_kr_service_key=None, use_sample_client_when_no_key=False))
    service.client = AsyncMock()
    service.client.fetch_status.return_value = FlightSourceResponse(
        source="kac_flight_status_gateway", flights=tuple(flights))
    payload = asyncio.run(service.get_status("GMP", date(2026, 5, 9)))
    assert payload["status"] == "success"
    assert len(payload["items"]) == 4
    grouped = next(item for item in payload["items"] if item["flight_number"] == "DL9123 / KE123")
    assert grouped["codeshare_flight_numbers"] == ["DL9123", "KE123"]
    assert grouped["marker_at"] == base["scheduled_at"]
    assert all("_codeshare_identity" not in item for item in payload["items"])


def test_krairport_flight_status_client_rate_limit_error_propagates() -> None:
    settings = Settings(data_go_kr_service_key="test-key")
    mock_client = _mock_krairport_client(flight_status=KrairportRateLimitError("LIMITED"))

    with patch("app.services.flight_status.KrairportClient", return_value=mock_client):
        client = KrairportFlightStatusClient(settings)
        with pytest.raises(KrairportRateLimitError):
            asyncio.run(client.fetch_status("GMP", date(2026, 5, 9)))


@pytest.mark.parametrize(("airport", "source", "route"), [
    ("GMP", "sample_flight_status", ("김포", "제주")),
    ("ICN", "sample_incheon_flight_status", ("인천", "파리/샤를드골")),
])
def test_sample_client_serves_keyless_examples_on_the_requested_day(airport, source, route) -> None:
    service = FlightStatusService(Settings(data_go_kr_service_key=None, use_sample_client_when_no_key=True))
    assert isinstance(service.client, FixtureFlightStatusClient)
    payload = asyncio.run(service.get_status(airport, date(2026, 5, 9)))
    assert payload["status"] == "sample" and payload["source"] == source
    departure = next(item for item in payload["items"] if item["direction"] == "departure")
    assert (departure["origin_airport"], departure["destination_airport"]) == route
    assert all(item["scheduled_at"].date().isoformat() in {"2026-05-08", "2026-05-09"} for item in payload["items"])
