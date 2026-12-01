"""T4 가격 분포 export: 자연키로 공개 가격 분포 계산을 그대로 내고, 인증·404·표본 부족·세대 없음을 가른다."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import FuelPriceSnapshot, FuelStation
from app.services.export_price_distribution import _fallback_product
from app.services.fuel_price_distribution import MINIMUM_SAMPLE
from app.services.fuel_statistics import OPINET, publish_fuel_statistics
from app.services.transport_collection import upsert_latest_fuel_prices
from test_service_exports import HEADERS, LOOPBACK_CLIENT, TOKEN, _run

PATH = "/v1/service/exports/fuel-stations/{key}/price-distribution"
PUBLIC = "/v1/transport/fuel/price-distribution"

# (id, 시도, 시도명, 시군구, 시군구명, {유종: 가격}). 자연키는 f"U{id}"다.
STATIONS = [
    (101, "01", "서울", "0101", "종로구", {"B027": 1600, "D047": 1500}),
    (102, "01", "서울", "0101", "종로구", {"B027": 1650}),
    (103, "01", "서울", "0101", "종로구", {"B027": 1700}),
    (104, "01", "서울", "0101", "종로구", {"B027": 1700, "D047": 1550}),
    (105, "01", "서울", "0101", "종로구", {"B027": 1800, "D047": 1600}),
    (106, "01", "서울", "0102", "중구", {"B027": 1900}),
    (107, "01", "서울", "0102", "중구", {"B027": 2000}),
    # 휘발유를 팔지 않는 주유소(경유만).
    (108, "01", "서울", "0101", "종로구", {"D047": 1450}),
    (109, "15", "충북", "1501", "옥천군", {"B027": 1500}),
]


async def _seed(session, stamp, *, publish: bool) -> None:
    for station_id, sido, sido_name, sigungu, sigungu_name, prices in STATIONS:
        session.add(FuelStation(
            id=station_id, source=OPINET, identity_key=f"station:U{station_id}", source_station_id=f"U{station_id}",
            name=f"주유소{station_id}", address=f"{sido_name} {sigungu_name}", query_level="sigungu", source_kinds=[],
            sido_value=sido, sido_name=sido_name, sigungu_value=sigungu, sigungu_name=sigungu_name,
            longitude=127.0 + station_id / 1000, latitude=37.5, first_seen_at=stamp, last_seen_at=stamp))
        await session.flush()
        for product, price in prices.items():
            session.add(FuelPriceSnapshot(fuel_station_id=station_id, source=OPINET, product_code=product,
                                          price=price, observed_at=stamp, collected_at=stamp))
    await session.flush()
    await upsert_latest_fuel_prices(session, collected_at=stamp)
    if publish:
        await publish_fuel_statistics(session, OPINET, stamp)


def _seeded_client(test_settings, *, publish: bool):
    test_settings.transport_service_export_token = TOKEN
    test_settings.trusted_hosts_csv = "testserver,127.0.0.1"
    with TestClient(create_app(test_settings), client=LOOPBACK_CLIENT) as client:
        _run(client, lambda session: _seed(session, datetime.now(timezone.utc), publish=publish))
        yield client


@pytest.fixture
def published(test_settings):
    yield from _seeded_client(test_settings, publish=True)


@pytest.fixture
def unpublished(test_settings):
    yield from _seeded_client(test_settings, publish=False)


def test_export_matches_public_distribution_for_the_same_station(published):
    response = published.get(PATH.format(key="U104"), headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["station_key"] == "U104"
    distribution = body["distribution"]
    # 같은 계산·같은 schema다(공개 경로는 내부 정수 id, export는 자연키로 찾는다).
    public = published.get(PUBLIC, params={"station_id": 104, "product_code": "B027"}).json()
    assert distribution == public
    assert distribution["product_code"] == "B027"
    station = distribution["station"]
    assert station["price"] == 1700 and station["sells_product"] is True
    assert [row["scope"] for row in station["comparisons"]] == ["sigungu", "sido", "nationwide"]
    # 파는 모든 유종의 시군구 등급(고른 유종이 먼저).
    assert [row["product_code"] for row in station["product_grades"]] == ["B027", "D047"]
    assert all(row["grade"] and row["grade_label"] for row in station["product_grades"])
    assert distribution["sigungu"]["sufficient"] is True and distribution["sigungu"]["histogram"]
    meta = body["meta"]
    assert meta["item_count"] == 2 and meta["source_status"] == "ok"
    # meta의 근거 시각은 계산에 쓴 공개 세대다.
    assert datetime.fromisoformat(meta["source_collected_at"]) == datetime.fromisoformat(distribution["generated_at"])


def test_export_product_choice_and_default_fallback(published):
    diesel = published.get(PATH.format(key="U104"), headers=HEADERS, params={"product_code": "D047"}).json()
    assert diesel["distribution"]["product_code"] == "D047"
    assert [row["product_code"] for row in diesel["distribution"]["station"]["product_grades"]] == ["D047", "B027"]
    # 휘발유를 팔지 않는 주유소는 생략 시 처음 파는 유종(경유)으로 계산한다.
    diesel_only = published.get(PATH.format(key="U108"), headers=HEADERS).json()["distribution"]
    assert diesel_only["product_code"] == "D047" and diesel_only["station"]["sells_product"] is True
    assert diesel_only["station"]["comparisons"]
    # 명시한 유종은 바꾸지 않는다 — 팔지 않으면 sells_product=false, comparisons=[]이고 등급은 그대로 준다.
    explicit = published.get(PATH.format(key="U108"), headers=HEADERS, params={"product_code": "B027"}).json()
    station = explicit["distribution"]["station"]
    assert explicit["distribution"]["product_code"] == "B027"
    assert station["sells_product"] is False and station["price"] is None and station["comparisons"] == []
    assert [row["product_code"] for row in station["product_grades"]] == ["D047"]
    assert _fallback_product(["K015", "C004", "B034"]) == "B034"
    assert _fallback_product([]) is None


def test_export_insufficient_sample_is_200_without_grade(published):
    response = published.get(PATH.format(key="U106"), headers=HEADERS)
    assert response.status_code == 200
    distribution = response.json()["distribution"]
    assert distribution["minimum_sample"] == MINIMUM_SAMPLE
    assert distribution["sigungu"]["station_count"] == 2 and distribution["sigungu"]["sufficient"] is False
    local = distribution["station"]["comparisons"][0]
    assert local["scope"] == "sigungu" and local["sufficient"] is False and local["grade"] is None
    assert local["grade_label"] is None
    # 시도(8곳)·전국은 표본이 충분해 등급이 있다.
    assert all(row["grade"] for row in distribution["station"]["comparisons"][1:])
    assert distribution["station"]["product_grades"][0]["grade"] is None


def test_export_etag_revalidates_and_gzip(published):
    first = published.get(PATH.format(key="U104"), headers=HEADERS)
    assert first.headers["cache-control"] == "private, no-cache"
    assert first.headers["etag"].startswith('W/"')
    cached = published.get(PATH.format(key="U104"), headers={**HEADERS, "If-None-Match": first.headers["etag"]})
    assert cached.status_code == 304 and not cached.content
    other = published.get(PATH.format(key="U104"), headers={**HEADERS, "If-None-Match": first.headers["etag"]},
                          params={"product_code": "D047"})
    assert other.status_code == 200
    zipped = published.get(PATH.format(key="U104"), headers={**HEADERS, "Accept-Encoding": "gzip"})
    assert zipped.headers["content-encoding"] == "gzip"
    assert zipped.json()["distribution"] == first.json()["distribution"]


def test_export_unknown_station_key_is_404_problem(published):
    response = published.get(PATH.format(key="NO-SUCH"), headers=HEADERS)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["detail"] == "주유소 자연키를 찾을 수 없습니다."


@pytest.mark.parametrize("params", [{"product_code": ""}, {"product_code": "x" * 21}])
def test_export_invalid_product_is_422(published, params):
    assert published.get(PATH.format(key="U104"), headers=HEADERS, params=params).status_code == 422


def test_export_without_a_published_generation_is_coded_503(unpublished):
    response = unpublished.get(PATH.format(key="U104"), headers=HEADERS)
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "EXPORT_NO_HISTORY" and body["detail"] == "공개된 유가 통계 세대가 없습니다."
    assert int(response.headers["retry-after"]) >= 1
    assert "etag" not in response.headers


def test_export_requires_service_token_and_allowed_peer(published):
    path = PATH.format(key="U104")
    assert published.get(path).status_code == 404
    assert published.get(path, headers={"X-Kor-Travel-Transport-Service-Token": "x" * 40}).status_code == 404
    # 같은 토큰이라도 허용 대역 밖 peer는 경로 자체가 없다(lifespan은 이미 위 client가 열었다).
    remote = TestClient(published.app, client=("192.168.1.50", 40000))
    assert remote.get(path, headers=HEADERS).status_code == 404
