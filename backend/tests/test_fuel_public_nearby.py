"""공개 유가 반경 검색의 모집단·정렬 순서·입력 계약."""

import math
from datetime import UTC, datetime, timedelta

import pytest

from app.models import FuelStatisticsPoint, FuelStatisticsState
from app.services.fuel_statistics import OPINET


PATH = "/v1/transport/fuel/nearby"
ORIGIN = {"latitude": 37.5, "longitude": 127.0}
QUERY = {**ORIGIN, "product_code": "B027"}


def test_nearby_ranks_full_published_circle_before_limiting(client):
    stamp = datetime.now(UTC)

    def point(key, price, north_m=0, *, longitude=127.0, product="B027", generation=stamp):
        return FuelStatisticsPoint(
            source=OPINET, station_key=key, product_code=product, generated_at=generation,
            name=f"주유소 {key}", price=price, longitude=longitude,
            latitude=ORIGIN["latitude"] + math.degrees(north_m / 6371008.8),
        )

    async def seed():
        async with client.app.state.session_factory() as session:
            session.add(FuelStatisticsState(source=OPINET, generated_at=stamp, day=stamp.date()))
            # 지도 한 페이지보다 많은 비싼 근거리 주유소가 먼저 들어간다.
            session.add_all(point(f"high-{i}", 1800) for i in range(301))
            session.add_all([
                point("inside", 1500, 9999.99),
                point("outside", 1000, 10000.01),
                point("box-corner", 1000, 9000, longitude=127.09),
                point("diesel", 1000, product="D047"),
                point("old", 1000, generation=stamp - timedelta(days=1)),
                point("unlocated", 1000, longitude=None),
                point("zero", 0),
                # 세 거리는 모두 400.00m로 표시된다. 거리까지 같은 두 곳만 키순이다.
                point("a-farther", 1600, 400.003),
                point("z-nearer", 1600, 400.001),
                point("y-nearer", 1600, 400.001),
            ])
            await session.commit()

    client.portal.call(seed)
    response = client.get(PATH, params=QUERY)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["collection"]["status"] == "ready"
    assert result["radius_m"] == 10_000 and result["sort_by"] == "price"
    product, = result["products"]
    assert product["product_code"] == "B027"
    assert product["station_count"] == 305 and product["ranking_truncated"]
    rows = product["ranked_stations"]
    assert [row["station_key"] for row in rows] == [
        "inside", "y-nearer", "z-nearer", "a-farther",
        "high-0", "high-1", "high-10", "high-100", "high-101", "high-102",
    ]
    assert [row["distance_m"] for row in rows[:4]] == [9999.99, 400, 400, 400]
    assert [row["price"] for row in rows[:5]] == [1500, 1600, 1600, 1600, 1800]

    diesel, = client.get(PATH, params={**QUERY, "product_code": "D047"}).json()["products"]
    assert diesel["station_count"] == 1 and diesel["ranked_stations"][0]["station_key"] == "diesel"
    empty, = client.get(PATH, params={**QUERY, "product_code": "K015"}).json()["products"]
    assert empty["station_count"] == 0 and empty["ranked_stations"] == []


def test_nearby_without_published_generation(client):
    result = client.get(PATH, params=QUERY).json()
    assert result["collection"]["status"] == "unavailable"
    product, = result["products"]
    assert product["station_count"] is None and product["ranked_stations"] == []


@pytest.mark.parametrize("params", [
    ORIGIN, {"product_code": "B027"}, {**QUERY, "product_code": "BAD"},
    {**QUERY, "product_code": ["B027", "D047"]}, {**QUERY, "latitude": 91},
    {**QUERY, "longitude": -181}, {**QUERY, "latitude": "NaN"},
])
def test_nearby_requires_coordinates_and_one_known_product(client, params):
    assert client.get(PATH, params=params).status_code == 422
