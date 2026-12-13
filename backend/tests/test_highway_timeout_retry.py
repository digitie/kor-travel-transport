"""고속도로 원천별 시간 초과와 단 한 번의 재조회 예산."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from krex import KrexAuthError, KrexQuotaExceededError, KrexTimeoutError
from sqlalchemy import select

from app.models import TransportCollectionState
from app.services.transport_collection import INCIDENT_SOURCE, TRAFFIC_SOURCE, HighwayPayload
from test_transport_collection import FakeTransportProvider

BOTH = (TRAFFIC_SOURCE, INCIDENT_SOURCE)


@pytest.mark.parametrize("raised", [False, True])
def test_simultaneous_timeout_retries_once_and_commits_recovered_sources(client, raised):
    service = client.app.state.transport_collection_service
    provider = service.provider = FakeTransportProvider()
    provider.enabled_sources = BOTH

    async def run():
        good = await provider.collect_highway()
        timeout = KrexTimeoutError("read timeout")
        first = timeout if raised else HighwayPayload(timeout, TimeoutError())
        provider.collect_highway = AsyncMock(side_effect=[first, good])
        async with client.app.state.session_factory() as session:
            summary = await service.collect(session, scope="highway")
            assert summary["status"] == "success"
            assert summary["traffic_snapshot_count"] == summary["incident_snapshot_count"] == 1
            states = (await session.scalars(select(TransportCollectionState).where(
                TransportCollectionState.source.in_(BOTH)))).all()
            assert len(states) == 2 and all(s.last_success_at and not s.last_error for s in states)
        assert [call.kwargs["sources"] for call in provider.collect_highway.await_args_list] == [BOTH, BOTH]

    client.portal.call(run)


async def test_timeout_retry_does_not_publish_six_flows_or_empty_incidents(client):
    service = client.app.state.transport_collection_service
    provider = service.provider = FakeTransportProvider()
    good = await provider.collect_highway()
    small = HighwayPayload(good.traffic * 6, (), complete_sources=BOTH)
    provider.collect_highway = AsyncMock(return_value=small)
    result = await service._confirm_highway_payload(
        HighwayPayload(KrexTimeoutError("flow"), KrexTimeoutError("incident")), BOTH,
        {TRAFFIC_SOURCE: 8356, INCIDENT_SOURCE: 350},
    )
    provider.collect_highway.assert_awaited_once_with(sources=BOTH)
    assert "shrank to 6 rows from 8356" in str(result.traffic)
    assert "empty incident set" in str(result.incidents)


async def test_timeout_retry_preserves_peer_and_quota_and_does_not_loop(client):
    service = client.app.state.transport_collection_service
    provider = service.provider = FakeTransportProvider()
    good = await provider.collect_highway()
    quota = KrexQuotaExceededError("quota")
    timeout = KrexTimeoutError("timeout")
    for peer in (good.traffic, KrexAuthError("auth"), quota):
        provider.collect_highway = AsyncMock(return_value=replace(good, incidents=quota))
        result = await service._confirm_highway_payload(HighwayPayload(peer, timeout), BOTH, {})
        provider.collect_highway.assert_awaited_once_with(sources=(INCIDENT_SOURCE,))
        assert result.traffic is peer and result.incidents is quota
    provider.collect_highway = AsyncMock(side_effect=TimeoutError())
    result = await service._confirm_highway_payload(HighwayPayload(timeout, timeout), BOTH, {})
    provider.collect_highway.assert_awaited_once_with(sources=BOTH)
    assert isinstance(result.traffic, Exception) and isinstance(result.incidents, Exception)
