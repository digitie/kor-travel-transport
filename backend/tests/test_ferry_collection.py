"""당일 여객선 전량 교체와 KOMSA 보조 항로의 국소 결측."""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from kric import (
    DataGoKrMaritimeClient,
    KricAuthError,
    KricInvalidParameterError,
    KricNetworkError,
    KricRateLimitError,
    KricServerError,
)
from sqlalchemy import select

from app.core import ops_console
from app.core.time_utils import now_utc, serialize_utc
from app.mobility import publish
from app.models import FerryVesselSpec, MobilityRecord
from app.services import mobility_collection as source

DAY = date(2026, 12, 21)


def _routes(count):
    return [
        {"lcns_seawy_cd": "L", "nvg_seawy_cd": str(i), "nvg_seawy_nm": f"항로{i}"}
        for i in range(count)
    ]


def _ship(i, day):
    return {
        "psnshp_cd": str(i),
        "psnshp_nm": f"선박{i}",
        "rlvt_ymd": day,
        "sail_tm": "1030",
        "lcns_seawy_cd": "L",
        "nvg_seawy_cd": str(i),
        "nvg_stts_cd": "01",
        "oport_cd": "P",
    }


def _provider(monkeypatch, routes, ships, *, schedule_error=None, split_routes=None):
    calls = []

    async def respond(self, request, **kwargs):
        params = request.url.params
        op = request.url.path.split("/")[-1]
        n, size = int(params["pageNo"]), int(params["numOfRows"])
        calls.append((op, n, size))
        if op == "get-ferry-route-info-v4":
            rows = [
                {**_ship(i, params["rlvtYmd"]), "portcl_cd": str(port)}
                for port, i in enumerate(ships)
            ]
        elif op == "get-oprt-rt-info-v3":
            rows = split_routes if size < 100 and split_routes is not None else routes
        else:
            assert op == "get-oprt-schd-info-v2"
            i = int(params["psnshpNm"].removeprefix("선박"))
            if schedule_error and i == ships[-1]:
                return httpx.Response(schedule_error, request=request, text="private")
            rows = [_ship(i, params["rlvtYmd"])]
        return httpx.Response(
            200,
            request=request,
            json={
                "response": {
                    "header": {"resultCode": "200"},
                    "body": {
                        "items": {"item": rows[(n - 1) * size : n * size]},
                        "totalCount": len(rows),
                        "pageNo": n,
                    },
                }
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    return calls


async def test_page_12_bad_route_retains_neighbors_and_all_statuses(
    monkeypatch, caplog
):
    routes = _routes(1827)
    del routes[1142]["nvg_seawy_cd"]
    # 같은 두 코드가 두 번 제공되면 기존처럼 연결하지 않는다.
    routes[1201] = routes[1200].copy()
    calls = _provider(monkeypatch, routes, [1, 1141, 1142, 1143, 1200, 1826])
    async with DataGoKrMaritimeClient("private") as client:
        items = await source.maritime(client, "ferry", DAY, None)
    assert [
        item["route"] and item["route"]["operating_route_code"] for item in items
    ] == [
        "1",
        "1141",
        None,
        "1143",
        None,
        "1826",
    ]
    assert all(item["schedule"]["vessel_code"] == item["vessel_code"] for item in items)
    route_calls = [(n, size) for op, n, size in calls if op == "get-oprt-rt-info-v3"]
    assert len(route_calls) == 19 + 4 + 5 + 5
    assert [(n, size) for n, size in route_calls if size == 1] == [
        (n, 1) for n in range(1141, 1146)
    ]
    assert "stage=route reason=missing_operating_code page=12 size=100" in caplog.text
    assert "omitted=1" in caplog.text and "unmatched status_rows=2" in caplog.text
    assert "private" not in caplog.text and "선박" not in caplog.text


@pytest.mark.parametrize(
    ("total", "bad"), [(5, 0), (25, 0), (105, 104), (125, 124), (200, 100), (200, 199)]
)
async def test_split_stops_at_known_end(monkeypatch, total, bad):
    routes = _routes(total)
    del routes[bad]["nvg_seawy_cd"]
    ships = [1, 177 if total == 200 else total - 2, bad]
    calls = _provider(monkeypatch, routes, ships)
    async with DataGoKrMaritimeClient("private") as client:
        items = await source.maritime(client, "ferry", DAY, None)
    assert [row["route"] and row["route"]["operating_route_code"] for row in items] == [
        str(ships[0]),
        str(ships[1]),
        None,
    ]
    assert all(row["schedule"] for row in items)
    assert all(
        (page - 1) * size < total
        for op, page, size in calls
        if op == "get-oprt-rt-info-v3"
    )


@pytest.mark.parametrize(
    ("initial", "changed"), [(250, 117), (250, 251), (101, 178), (101, None)]
)
def test_split_total_change_preserves_generation(
    client, monkeypatch, caplog, initial, changed
):
    factory = client.app.state.session_factory
    old = now_utc() - timedelta(days=2)
    routes = _routes(251)
    del routes[100]["nvg_seawy_cd"]
    calls = _provider(
        monkeypatch,
        routes[:initial],
        [1, 177],
        split_routes=routes[:changed] if changed else None,
    )

    if changed is None:
        original = httpx.AsyncClient.send

        async def missing_last_total(self, request, **kwargs):
            response = await original(self, request, **kwargs)
            if calls[-1] != ("get-oprt-rt-info-v3", 101, 1):
                return response
            payload = response.json()
            del payload["response"]["body"]["totalCount"]
            return httpx.Response(200, request=request, json=payload)

        monkeypatch.setattr(httpx.AsyncClient, "send", missing_last_total)

    async def run():
        async with factory.begin() as conn:
            await publish(conn, "ferry", [{"name": "old"}], old)
            await publish(conn, "forecast", [{"vessel_code": "1", "vessel_name": "선박1"}], old)
        with pytest.raises(KricServerError, match="totalCount"):
            await source.collect(factory, "ferry", "private")
        async with factory.begin() as conn:
            (row,) = (
                await conn.scalars(
                    select(MobilityRecord).where(MobilityRecord.dataset == "ferry")
                )
            ).all()
            assert row.payload == {"name": "old"}
            assert serialize_utc(row.collected_at) == serialize_utc(old)

    asyncio.run(run())
    assert not any(op == "get-oprt-schd-info-v2" for op, _, _ in calls)
    assert "stage=route reason=pagination" in caplog.text


@pytest.mark.parametrize(
    ("bad", "page", "size"),
    [
        (100, 102, 1),
        (0, 2, 100),
        (100, 3, 100),
        (100, 2, 100),
        (100, 5, 25),
        (100, 21, 5),
        (100, 101, 1),
        (0, 1, 100),
    ],
)
async def test_known_total_cannot_disappear_after_split(monkeypatch, bad, page, size):
    routes = _routes(250)
    del routes[bad]["nvg_seawy_cd"]
    calls = _provider(monkeypatch, routes, [1, 177])
    original = httpx.AsyncClient.send

    async def missing_total(self, request, **kwargs):
        response = await original(self, request, **kwargs)
        if calls[-1] != ("get-oprt-rt-info-v3", page, size):
            return response
        payload = response.json()
        del payload["response"]["body"]["totalCount"]
        return httpx.Response(200, request=request, json=payload)

    monkeypatch.setattr(httpx.AsyncClient, "send", missing_total)
    async with DataGoKrMaritimeClient("private") as client:
        with pytest.raises(KricServerError, match="totalCount"):
            await source.maritime(client, "ferry", DAY, None)
    assert calls[-1] == ("get-oprt-rt-info-v3", page, size)


@pytest.mark.parametrize(
    ("total", "missing"),
    [
        (0, ()),
        (1, (0,)),
        (5, (0, 1, 2, 3, 4)),
        (25, (0, 12, 24)),
        (100, (0, 49, 99)),
        (101, (100,)),
    ],
)
async def test_empty_or_missing_routes_keep_status_and_schedule(
    monkeypatch, total, missing
):
    routes = _routes(total)
    for index in missing:
        del routes[index]["nvg_seawy_cd"]
    calls = _provider(monkeypatch, routes, [0, 3])
    async with DataGoKrMaritimeClient("private") as client:
        items = await source.maritime(client, "ferry", DAY, None)
    assert len(items) == 2
    assert all(row["schedule"] for row in items)
    assert [row["route"] is not None for row in items] == [
        i < total and i not in missing for i in (0, 3)
    ]
    pages = [(p, n) for op, p, n in calls if op == "get-oprt-rt-info-v3"]
    assert 1 <= len(pages) <= 100
    assert all((p - 1) * n < total for p, n in pages) if total else pages == [(1, 100)]


@pytest.mark.parametrize(
    ("field", "value"),
    [("totalCount", 178), ("totalCount", None), ("pageNo", None), ("pageNo", 102)],
)
async def test_last_invalid_row_must_match_page_metadata(monkeypatch, field, value):
    routes = _routes(101)
    del routes[-1]["nvg_seawy_cd"]
    calls = _provider(monkeypatch, routes, [1, 100])
    original = httpx.AsyncClient.send

    async def changed(self, request, **kwargs):
        response = await original(self, request, **kwargs)
        if calls[-1] != ("get-oprt-rt-info-v3", 101, 1):
            return response
        payload = response.json()
        body = payload["response"]["body"]
        if value is None:
            del body[field]
        else:
            body[field] = value
        return httpx.Response(200, request=request, json=payload)

    monkeypatch.setattr(httpx.AsyncClient, "send", changed)
    async with DataGoKrMaritimeClient("private") as client:
        with pytest.raises(KricServerError, match=field):
            await source.maritime(client, "ferry", DAY, None)
    assert calls[-1] == ("get-oprt-rt-info-v3", 101, 1)
    assert len(calls) == 6  # 상태 1회와 항로 5회, 추가 재조회 없음


@pytest.mark.parametrize("field", ["lcns_seawy_cd", "nvg_seawy_nm"])
async def test_another_missing_field_is_fatal_even_inside_split(monkeypatch, field):
    routes = _routes(70)
    del routes[0]["nvg_seawy_cd"]
    del routes[19][field]
    calls = _provider(monkeypatch, routes, [2])
    async with DataGoKrMaritimeClient("private") as client:
        with pytest.raises(KricServerError):
            await source.maritime(client, "ferry", DAY, None)
    assert not any(op == "get-oprt-schd-info-v2" for op, _, _ in calls)


async def test_missing_route_does_not_expand_without_bound(monkeypatch):
    routes = _routes(100)
    for row in routes:
        del row["nvg_seawy_cd"]
    calls = _provider(monkeypatch, routes, [1])
    async with DataGoKrMaritimeClient("private") as client:
        with pytest.raises(ValueError, match="한도"):
            await source.maritime(client, "ferry", DAY, None)
    assert len(calls) == 101  # 상태 한 번과 항로 100회


def test_failed_second_ship_preserves_old_generation(client, monkeypatch, caplog):
    factory = client.app.state.session_factory
    old = now_utc() - timedelta(days=2)
    calls = _provider(monkeypatch, _routes(3), [1, 2], schedule_error=503)

    async def run():
        async with factory.begin() as conn:
            await publish(conn, "ferry", [{"name": "old"}], old)
            await publish(conn, "forecast", [{"vessel_code": "1", "vessel_name": "선박1"}], old)
        with pytest.raises(KricServerError):
            await source.collect(factory, "ferry", "private")
        async with factory.begin() as conn:
            (row,) = (
                await conn.scalars(
                    select(MobilityRecord).where(MobilityRecord.dataset == "ferry")
                )
            ).all()
            assert row.payload == {"name": "old"}
            assert serialize_utc(row.collected_at) == serialize_utc(old)

    asyncio.run(run())
    assert len(calls) == 4 + source.FERRY_STAGE_RETRIES
    assert (
        "stage=schedule reason=http_transient page=1 size=100 vessel_index=2"
        in caplog.text
    )
    assert "retry=True" in caplog.text and "retry=False" in caplog.text
    assert "private" not in caplog.text


def _client():
    return SimpleNamespace(
        get_coastal_ferry_statuses=AsyncMock(),
        _komsa_payload=AsyncMock(),
        get_coastal_ferry_schedules=AsyncMock(),
    )


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (KricAuthError, "auth"),
        (KricRateLimitError, "quota"),
        (KricInvalidParameterError, "parameter"),
        (KricServerError, "server_unknown"),
    ],
)
async def test_no_retry_or_raw_error(error, reason, caplog):
    client = _client()
    exc = error("private https://invalid.test/?serviceKey=secret")
    client.get_coastal_ferry_statuses.side_effect = exc
    with pytest.raises(error) as caught:
        await source.maritime(client, "ferry", DAY, None)
    assert caught.value is exc
    client.get_coastal_ferry_statuses.assert_awaited_once()
    assert f"stage=status reason={reason}" in caplog.text
    assert "private" not in caplog.text and "secret" not in caplog.text


async def test_retry_checks_owner_first(monkeypatch):
    client = _client()
    client.get_coastal_ferry_statuses.side_effect = KricNetworkError()
    owner = Mock(side_effect=RuntimeError("owner"))
    monkeypatch.setattr(source.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="owner"):
        await source.maritime(client, "ferry", DAY, None, check_owner=owner)
    client.get_coastal_ferry_statuses.assert_awaited_once()


def test_vessel_query_redacted():
    url = ops_console.redact_call_url(
        "https://apis.data.go.kr/a?psnshpNm=private&serviceKey=hidden"
    )
    assert "private" not in url and "hidden" not in url


async def test_full_scale_one_query_per_vessel_and_page_local_retry(monkeypatch):
    routes = _routes(1827)
    del routes[1125]["nvg_seawy_cd"]
    calls = _provider(monkeypatch, routes, [i % 98 for i in range(2077)])
    original = httpx.AsyncClient.send
    attempts = []

    async def transient(self, request, **kwargs):
        if request.url.path.endswith("get-ferry-route-info-v4"):
            attempts.append(int(request.url.params["pageNo"]))
            if attempts == [1, 2]:
                return httpx.Response(502, request=request)
        return await original(self, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", transient)
    sleep = AsyncMock()
    monkeypatch.setattr(source.asyncio, "sleep", sleep)
    async with DataGoKrMaritimeClient("private") as client:
        items = await source.maritime(client, "ferry", DAY, None)
    assert attempts == [1, 2, *range(2, 22)]
    assert len(calls) == 21 + 33 + 98
    assert len(items) == 2077
    assert all(item["schedule"] and item["route"] for item in items)
    sleep.assert_awaited_once_with(2)


@pytest.mark.parametrize("wrong", ["date", "vessel", "empty"])
async def test_schedule_scope_mismatch_aborts(monkeypatch, wrong):
    # 기준일 당일에 부른다. 지난 날짜면 빈 스케줄을 받아들인다.
    monkeypatch.setattr(source, "now_utc", lambda: datetime(2026, 12, 21, 3, tzinfo=UTC))
    _provider(monkeypatch, _routes(2), [1])
    async with DataGoKrMaritimeClient("private") as client:
        original = client.get_coastal_ferry_schedules

        async def other(**kwargs):
            if wrong == "empty":
                return []
            if wrong == "date":
                kwargs["schedule_date"] = DAY - timedelta(days=1)
            else:
                kwargs["vessel_name"] = "선박0"
            return await original(**kwargs)

        monkeypatch.setattr(client, "get_coastal_ferry_schedules", other)
        with pytest.raises(ValueError, match="여객선"):
            await source.maritime(client, "ferry", DAY, None)


def test_dagster_preserves_error_type_without_exception_message(
    client, monkeypatch, capsys, caplog
):
    from app.dagster import definitions as dag

    settings = SimpleNamespace(
        database_url=client.app.state.settings.database_url, data_go_kr_service_key="private",
        komsa_daily_call_limit=100,
    )
    monkeypatch.setattr(dag, "_settings", lambda: settings)

    async def denied(*args, **kwargs):
        raise KricServerError("private https://invalid.test/?serviceKey=secret")

    async def forecast():
        async with client.app.state.session_factory.begin() as conn:
            await publish(conn, "forecast", [{"vessel_code": "1", "vessel_name": "선박1"}], now_utc())

    asyncio.run(forecast())
    monkeypatch.setattr(DataGoKrMaritimeClient, "get_coastal_ferry_statuses", denied)
    result = dag.MOBILITY_JOBS["ferry"].execute_in_process(raise_on_error=False)
    assert not result.success
    (failure,) = result.get_step_failure_events()
    metadata = failure.step_failure_data.user_failure_data.metadata
    assert metadata["error_type"].value == "kric.exceptions.KricServerError"
    logs = str(capsys.readouterr()) + caplog.text
    assert "stage=status reason=server_unknown" in logs
    assert "private" not in str(result.all_events) + logs
    assert "serviceKey=secret" not in str(result.all_events) + logs


@pytest.mark.parametrize("stage", ["status", "specs"])
@pytest.mark.parametrize("code", ["429", "22", "23", "117"])
async def test_specs_quota_stops_at_first_denial(client, monkeypatch, caplog, stage, code):
    calls = []

    async def respond(self, request, **kwargs):
        params = request.url.params
        status = request.url.path.endswith("/get-ferry-route-info-v4")
        if status:
            rows = [_ship(i, params["rlvtYmd"]) for i in (1, 1, 2, 3)]
        else:
            assert request.url.path.endswith("/get-psnshpspec-v3")
            rows = [{"psnshp_cd": "1", "psnshp_nm": "선박1"}]
        calls.append(params.get("psnshpNm"))
        if len(calls) == (1 if stage == "status" else 3):
            return httpx.Response(
                429 if code == "429" else 200,
                request=request,
                json={
                    "response": {"header": {"resultCode": code, "resultMsg": "private"}}
                },
            )
        return httpx.Response(
            200,
            request=request,
            json={
                "response": {
                    "header": {"resultCode": "200"},
                    "body": {
                        "items": {"item": rows},
                        "totalCount": len(rows),
                        "pageNo": 1,
                    },
                }
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    # 운항상태에서 막히면 실패, 선박 하나라도 받았으면 받은 만큼 남기고 멈춘다.
    factory = client.app.state.session_factory
    if stage == "status":
        with pytest.raises(KricRateLimitError):
            await source.collect(factory, "specs", "private")
    else:
        assert await source.collect(factory, "specs", "private") == 1
    async with factory() as session:
        received = await session.scalars(select(FerryVesselSpec.vessel_code).where(FerryVesselSpec.payload.is_not(None)))
        assert list(received) == ([] if stage == "status" else ["1"])
    assert calls == ([None] if stage == "status" else [None, "선박1", "선박2"])
    assert f"KOMSA specs stage={stage} reason=quota" in caplog.text
    assert "retry=False" in caplog.text
    assert "private" not in caplog.text and "선박2" not in caplog.text


def _growing(monkeypatch, versions):
    """운항상태를 부를 때마다 `versions`의 다음 목록을 준다."""
    calls = []

    async def respond(self, request, **kwargs):
        params = request.url.params
        n, size = int(params["pageNo"]), int(params["numOfRows"])
        rows = versions[min(len(calls), len(versions) - 1)]
        calls.append(n)
        return httpx.Response(200, request=request, json={"response": {
            "header": {"resultCode": "200"},
            "body": {"items": {"item": [
                {**_ship(ship, params["rlvtYmd"]), "portcl_cd": port, **(more[0] if more else {})}
                for ship, port, *more in rows[(n - 1) * size : n * size]
            ]}, "totalCount": len(rows), "pageNo": n},
        }})

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    return calls


async def _read_status(limit=100, spent=0):
    report, used = {}, spent

    async def reserve(_operation):
        nonlocal used
        used += 1
        return used

    async with DataGoKrMaritimeClient("private") as client:
        read = source._ferry_reader("ferry", None, logging.getLogger("ferry"), reserve, day=DAY, daily_limit=limit,
                                    report=report)
        rows = await read("status", client.get_coastal_ferry_statuses, schedule_date=DAY)
    return [(int(row["vessel_code"]), row["port_code"]) for row in rows], report


@pytest.mark.parametrize("at", [0, 50, 98, 99, 100, 150, 250])
async def test_status_growing_while_read_keeps_every_starting_row_once(monkeypatch, at):
    start = [(i, "A") for i in range(250)]
    added = [(900, "B"), (901, "B")]
    calls = _growing(monkeypatch, [start, start[:at] + added + start[at:]])
    rows, report = await _read_status()
    assert calls == [1, 2, 3]
    assert len(rows) == len(set(rows)) and set(start) <= set(rows)
    late = len(set(rows) - set(start))
    # 이미 읽은 첫 쪽에 끼어든 행만 받지 못한다.
    assert late == (0 if at < 99 else 1 if at == 99 else 2)
    assert report == {"status_rows_grown": 2, "status_rows_repeated": 2 - late, "status_rows_missed": 2 - late}


async def test_status_growth_can_add_a_page_and_keeps_provider_duplicates(monkeypatch):
    # 공급자가 원래 두 번 준 행은 늘어난 것이 없으면 빼지 않는다.
    start = [(i, "A") for i in range(99)] + [(7, "A"), (7, "A")]
    calls = _growing(monkeypatch, [start])
    rows, report = await _read_status()
    assert (calls, rows, report) == ([1, 2], start, {})
    grown = [(i, "A") for i in range(101)]
    calls = _growing(monkeypatch, [grown, grown, grown + [(500 + i, "B") for i in range(120)]])
    rows, report = await _read_status()
    assert (calls, rows, report) == ([1, 2], grown, {})
    calls = _growing(monkeypatch, [grown, grown + [(500 + i, "B") for i in range(120)]])
    rows, report = await _read_status()
    assert calls == [1, 2, 3] and len(rows) == 221
    assert report == {"status_rows_grown": 120, "status_rows_repeated": 0, "status_rows_missed": 0}


def _event(at, status="5", **values):
    return {"nvg_stts_cd": status, "nvg_stts_chg_dt": at, **values}


async def test_status_repeated_event_keeps_later_values_and_other_events(monkeypatch):
    # 같은 배가 같은 항구에서 상태만 바꾼 행은 서로 다른 기록이고, 인원과 이름만 달라져 다시 나온 행은 같은 기록이다.
    start = [(i, "A") for i in range(97)] + [
        (500, "A", _event("20261224075148")), (500, "A", _event("20261224075407", "4")),
        (500, "A", _event("20261224081126", emkt_nope="1", portcl_nm="항구")), (501, "A")]
    again = start[:99] + [(500, "A", _event("20261224081126", emkt_nope="7", portcl_nm="새 이름")), (501, "A")]
    _growing(monkeypatch, [start, [(900, "B"), *again]])
    async with DataGoKrMaritimeClient("private") as client:
        rows, counts = await source.status_pages(
            client.get_coastal_ferry_statuses, check_budget=lambda *_: None, schedule_date=DAY)
    events = [(row["status_changed_at"], row["embarked_count"]) for row in rows if row["vessel_code"] == "500"]
    assert events == [("20261224075148", None), ("20261224075407", None), ("20261224081126", "7")]
    assert len(rows) == 101
    assert counts == {"status_rows_grown": 1, "status_rows_repeated": 1, "status_rows_missed": 1}


async def test_status_shrinking_is_rejected(monkeypatch):
    rows = [(i, "A") for i in range(250)]
    _growing(monkeypatch, [rows, rows[1:]])
    with pytest.raises(KricServerError, match="totalCount"):
        await _read_status()


@pytest.mark.parametrize(("limit", "spent", "stopped"), [(100, 0, False), (6, 0, False), (5, 0, True), (100, 95, True)])
async def test_status_stops_before_daily_limit_when_pages_do_not_fit(monkeypatch, caplog, limit, spent, stopped):
    calls = _growing(monkeypatch, [[(i, "A") for i in range(250)]])
    if not stopped:
        assert len((await _read_status(limit, spent))[0]) == 250
        return
    with pytest.raises(source.CollectionRestart) as error:
        await _read_status(limit, spent)
    assert calls == [1] and (error.value.stage, error.value.done, error.value.total) == ("status", 1, 3)
    assert "reason=call_limit pages=3" in caplog.text
