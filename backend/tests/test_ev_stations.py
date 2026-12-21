"""전기차 충전소 공개 조회와 Map 공급 계약. 외부 연결 없이 게시본으로 검증한다."""

import asyncio

import httpx
import pytest

from app.core.time_utils import now_utc
from app.mobility import publish
from app.models import MobilityRecord

PUBLIC = "/v1/transport/ev/stations"


def example(sid="A01", *, located=True):
    return dict(
        provider_id=sid, name="시청_" + sid, address="중앙로 100%", operator="공단", hours="24시간",
        latitude=37.5 if located else None, longitude=127.1 if located else None,
        raw={"key": "숨김"}, phone="숨김", note="숨김", available=99,
        chargers=[
            dict(id="01", kind="04", kw=100, status="2", updated="20261221160000", raw="숨김"),
            dict(id="02", kind=None, kw=None, status="2", updated="20261301000000", phone="숨김"),
        ],
    )


def save(client, *rows, at=None):
    async def run():
        async with client.app.state.session_factory.begin() as session:
            await publish(session, "ev", list(rows), at or now_utc())

    asyncio.run(run())


def test_ev_read_only_contract(client, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("조회 중 외부 호출")

    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    for path in (PUBLIC, PUBLIC + "/A01"):
        missing = client.get(path)
        assert missing.status_code == 503 and missing.json()["code"] == "EXPORT_NO_HISTORY"
    save(client, example(), example("B", located=False))
    page = client.get(PUBLIC, params={"limit": 1}).json()
    assert page["has_more"] and page["collected_at"].endswith("Z")
    item, = page["items"]
    assert item == dict(
        station_id="A01", provider_id="A01", name="시청_A01", address="중앙로 100%", operator="공단",
        hours="24시간", latitude=37.5, longitude=127.1, total=2, max_kw=100, available=1,
        chargers=[
            dict(id="01", kind="04", kw=100, status="2", updated="20261221160000"),
            dict(id="02", kind=None, kw=None, status=None, updated=None),
        ],
    )
    pin = {"generation": page["generation"]}
    assert client.get(PUBLIC + "/A01", params=pin).json() == dict(item=item, collected_at=page["collected_at"], **pin)
    assert client.get(PUBLIC + "/unknown").status_code == 404
    second = client.get(PUBLIC, params=dict(pin, offset=1)).json()
    assert not second["has_more"] and second["items"][0]["latitude"] is None
    for path in (PUBLIC, "/v1/transport/mobility/ev"):
        assert "숨김" not in client.get(path).text
        assert client.get(path, params={"q": "숨김"}).json()["items"] == []
        assert client.get(path, params={"q": "시청_A01"}).json()["items"][0]["provider_id"] == "A01"
    for q in ("공단", "중앙로", "100%", "시청_"):
        assert len(client.get(PUBLIC, params={"q": q}).json()["items"]) == 2
    for q in ("시청%", "시청__", "없는 이름"):
        assert client.get(PUBLIC, params={"q": q}).json()["items"] == []
    save(client, example("B"), example())
    for path in (PUBLIC, PUBLIC + "/A01"):
        assert client.get(path, params=pin).status_code == 409
    assert client.get(PUBLIC + "/A01").json()["item"] == item


def test_ev_bounds(client):
    save(client, example(), example("B", located=False), dict(example("C"), longitude=128))
    box = dict(min_longitude=127.1, min_latitude=37, max_longitude=127.9, max_latitude=37.5)
    assert [r["station_id"] for r in client.get(PUBLIC, params=box).json()["items"]] == ["A01"]
    assert not client.get(PUBLIC, params=dict(box, q="B")).json()["items"]
    for bad in (dict(min_longitude=125), dict(box, min_latitude=39), dict(box, max_longitude=181),
                dict(box, min_latitude="nan"), dict(q="a" * 101), dict(limit=1001), dict(offset=-1),
                dict(generation="bad"), dict(q="a\0b")):
        assert client.get(PUBLIC, params=bad).status_code == 422


def test_ev_missing_head_is_not_no_history(client):
    async def run():
        async with client.app.state.session_factory.begin() as session:
            session.add(MobilityRecord(dataset="ev", ordinal=1, collected_at=now_utc(), payload=example(), search_text=""))

    asyncio.run(run())
    response = client.get(PUBLIC)
    assert response.status_code == 503 and response.json()["code"] == "EXPORT_SOURCE_INCONSISTENT"


EXPORT = "/v1/service/exports/ev-stations"
HEADERS = {"X-Kor-Travel-Transport-Service-Token": "x" * 40}


@pytest.fixture
def map_client(test_settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    test_settings.transport_service_export_token = "x" * 40
    with TestClient(create_app(test_settings), client=("127.0.0.1", 50000)) as client:
        yield client


def test_ev_map_pages(map_client):
    """Map _iter_transport_export가 읽는 페이지·세대·자연키 계약."""
    client = map_client
    missing = client.get(EXPORT, headers=HEADERS)
    assert missing.status_code == 503 and missing.json()["code"] == "EXPORT_NO_HISTORY"
    assert missing.headers["Retry-After"]
    save(client, example(), example("B", located=False))
    first = client.get(EXPORT, params={"limit": 1}, headers=HEADERS)
    assert first.status_code == 200
    page = first.json()
    assert page["has_more"] is True and page["next_cursor"]
    assert page["collection"] == {
        "source": "keco_ev", "failed": False, "stale": False,
        "last_success_at": page["collected_at"], "full_collected_at": page["collected_at"],
    }
    public = client.get(PUBLIC).json()
    assert page["generation"] == public["generation"]
    assert page["items"] == [dict(public["items"][0], natural_key="A01", source="keco_ev")]
    cursor = {"cursor": page["next_cursor"]}
    second = client.get(EXPORT, params=cursor, headers=HEADERS).json()
    assert second["collection"] == page["collection"]
    assert second["items"] == [dict(public["items"][1], natural_key="B", source="keco_ev")]
    assert second["has_more"] is False and second["next_cursor"] is None
    for bad in ("", "1", "bogus", page["generation"] + ".2147483648", page["generation"] + ".3"):
        assert client.get(EXPORT, params={"cursor": bad}, headers=HEADERS).status_code == 422
    assert client.get(EXPORT, params={"limit": 1001}, headers=HEADERS).status_code == 422
    save(client, example("B"), example("A01"))
    assert client.get(EXPORT, params=cursor, headers=HEADERS).status_code == 409
    assert "숨김" not in client.get("/v1/service/exports/mobility/ev", headers=HEADERS).text


def test_ev_export_stale_and_gap(map_client):
    from datetime import timedelta

    from sqlalchemy import delete

    client = map_client
    save(client, dict(example(), full_collected_at=(now_utc() - timedelta(days=94)).isoformat()))
    assert client.get(PUBLIC).status_code == 200
    stale = client.get(EXPORT, headers=HEADERS)
    assert stale.status_code == 503 and stale.json()["code"] == "EXPORT_SOURCE_NOT_CURRENT"
    save(client, example(), example("B"), example("C"))

    async def corrupt():
        async with client.app.state.session_factory.begin() as session:
            await session.execute(delete(MobilityRecord).where(
                MobilityRecord.dataset == "ev", MobilityRecord.ordinal == 1,
            ))

    asyncio.run(corrupt())
    gap = client.get(EXPORT, params={"limit": 1}, headers=HEADERS)
    assert gap.status_code == 503 and gap.json()["code"] == "EXPORT_SOURCE_INCONSISTENT"


@pytest.mark.parametrize("total", [2, 3])
def test_ev_refuses_incomplete_generation(client, monkeypatch, total):
    from app.services.mobility_collection import collect

    save(client, example())
    before = client.get(PUBLIC).json()

    async def response(self, url, params):
        page = params["pageNo"]
        return httpx.Response(200, request=httpx.Request("GET", url), text=f"""
            <response><resultCode>00</resultCode><pageNo>{page}</pageNo>
            <totalCount>{total if page == 1 else 2}</totalCount>
            <item><statId>S</statId><statNm>시청</statNm><chgerId>01</chgerId></item></response>""")

    monkeypatch.setattr(httpx.AsyncClient, "get", response)
    with pytest.raises(ValueError, match="중복" if total == 2 else "총건수"):
        asyncio.run(collect(client.app.state.session_factory, "ev", "fixture"))
    assert client.get(PUBLIC).json() == before
