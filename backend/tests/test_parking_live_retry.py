"""주차장 API의 페이지 재시도와 저장 경계. 실제 HTTP 전송은 하지 않는다."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import datagokr
import httpx
import pytest
from datagokr.exceptions import ApiErrorResponse, ResponseParseError, TransportError
from sqlalchemy import func, select

from app.core.time_utils import now_utc
from app.dagster.recovery import CollectionLeaseLost
from app.models import MobilityCheckpoint, MobilityRecord
from app.services import mobility_collection as source


def page(key="a", number=1, total=1, **fields):
    row = SimpleNamespace(raw={"prk_center_id": key, **fields})
    return SimpleNamespace(page_no=number, total_pages=total, total_count=total, items=[row])


@pytest.fixture
def api(monkeypatch):
    wait = AsyncMock()
    monkeypatch.setattr(source, "asyncio", SimpleNamespace(sleep=wait, CancelledError=asyncio.CancelledError))
    return SimpleNamespace(facilities=AsyncMock(), operations=AsyncMock(), wait=wait)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_retry_only_failed_page_and_keep_join(api, caplog, status):
    caplog.set_level(logging.INFO, logger=source.__name__)
    api.facilities.side_effect = [
        page("a", 1, 2, prk_plce_nm="A"), TransportError("private", status), page("b", 2, 2, prk_plce_nm="B"),
    ]
    api.operations.return_value = page("b", opertn_bs_free_time=15)
    rows = await source.lots(SimpleNamespace(parking_info=api), True, now_utc())
    assert [(r["name"], r["free_minutes"], r["available_spaces"]) for r in rows] == [
        ("A", None, None), ("B", 15, None),
    ]
    assert api.facilities.await_args_list == [call(page_no=n, num_of_rows=100) for n in (1, 2, 2)]
    api.wait.assert_awaited_once_with(2)
    assert "stage=facilities page=2 size=100 attempt=1 reason=http" in caplog.text
    assert f"status={status} retry=True" in caplog.text
    assert "attempt=2 recovered=True" in caplog.text
    assert "private" not in caplog.text


@pytest.mark.parametrize("error", [
    *(TransportError("private", code) for code in (400, 401, 403, 408, 429, 501, 505, 599, "503", 503.0)),
    TransportError("private HTTP 503"),
    TransportError("HTTP transport failed after 3 attempts private"),
    TransportError("HTTP transport failed after 3 attempts", 429),
    ApiErrorResponse("503", "private"), ResponseParseError("private"),
    httpx.ReadTimeout("private"), ValueError("private"), asyncio.CancelledError("private"),
])
async def test_no_other_retry_or_raw_diagnostics(api, caplog, error):
    api.facilities.return_value = page()
    api.operations.side_effect = error
    with pytest.raises(type(error)) as caught:
        await source.lots(SimpleNamespace(parking_info=api), True, now_utc())
    assert caught.value is error
    api.operations.assert_awaited_once()
    api.wait.assert_not_awaited()
    assert "stage=operations page=1" in caplog.text and "retry=False" in caplog.text
    assert "private" not in caplog.text


async def test_terminal_owner_during_backoff_stops_second_call(api):
    api.facilities.side_effect = TransportError("private", 503)
    owner = Mock(side_effect=[None, CollectionLeaseLost("revoked")])
    with pytest.raises(CollectionLeaseLost):
        await source.lots(SimpleNamespace(parking_info=api), True, now_utc(), check_owner=owner)
    api.wait.assert_awaited_once_with(2)
    api.facilities.assert_awaited_once()
    api.operations.assert_not_awaited()


async def test_stage_budget_failure_keeps_snapshot_and_next_run_resumes(client, api, monkeypatch, caplog):
    factory = client.app.state.session_factory
    async with factory.begin() as session:
        await source.publish(session, "parking-live", [{"name": "previous"}], now_utc())
    # 앞 단계에서 재시도를 써도 다음 단계의 몫은 줄지 않는다.
    api.facilities.side_effect = [TransportError("private", 502), page(prk_plce_nm="A")]
    api.operations.side_effect = TransportError("private", 504)
    manager = Mock()
    manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(parking_info=api))
    manager.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(datagokr, "DataGoKrClient", Mock(return_value=manager))
    with pytest.raises(TransportError):
        await source.collect(factory, "parking-live", "fixture")
    assert api.operations.await_count == 1 + source.PARKING_STAGE_RETRIES
    assert [x.args[0] for x in api.wait.await_args_list] == [2, 2, 4, 8, 16, 32]
    assert "stage=operations page=1 size=100 attempt=6 reason=http status=504 retry=False" in caplog.text
    async with factory() as session:
        row, = await session.scalars(select(MobilityRecord).where(MobilityRecord.dataset == "parking-live"))
        assert row.payload == {"name": "previous"}

    # 다음 실행은 끝난 시설 단계를 다시 부르지 않는다. 게시하면 저장본을 비운다.
    api.operations.side_effect = None
    api.operations.return_value = page(opertn_bs_free_time=15)
    assert await source.collect(factory, "parking-live", "fixture") == 1
    assert api.facilities.await_count == 2
    async with factory() as session:
        row, = await session.scalars(select(MobilityRecord).where(MobilityRecord.dataset == "parking-live"))
        assert (row.payload["name"], row.payload["free_minutes"]) == ("A", 15)
        assert await session.scalar(select(func.count()).select_from(MobilityCheckpoint)) == 0


async def test_cancel_backoff_never_reissues_request(api):
    api.facilities.side_effect = TransportError("private", 503)
    api.wait.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await source.lots(SimpleNamespace(parking_info=api), True, now_utc())
    api.facilities.assert_awaited_once()
    api.operations.assert_not_awaited()


async def test_recovered_response_still_must_match_page(api):
    api.facilities.side_effect = [TransportError("private", 503), page(number=2)]
    with pytest.raises(ValueError, match="주차장 페이지 변경"):
        await source.lots(SimpleNamespace(parking_info=api), True, now_utc())
    assert api.facilities.await_count == 2
    api.operations.assert_not_awaited()
