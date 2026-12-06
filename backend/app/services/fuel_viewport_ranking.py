"""공개 유가 순위의 단일 유종 페이지. 같은 모집단에서 전체 개수와 현재 페이지를 읽는다."""
from sqlalchemy import String, cast, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import FuelStation, FuelStatisticsPoint
from app.schemas import (
    FuelSearchStation, PublicFuelPageProduct, PublicFuelPageResponse, PublicFuelRadiusRequest, PublicFuelViewportRequest,
)
from app.services.fuel_search import PRODUCT_NAMES, circle_bounds_conditions, collection_metadata, distance_expression
from app.services.fuel_station_filters import FLAG_COLUMNS, OPINET, FuelStationFilters, fixed_generation, station_for_point


def fuel_page_statement(generated_at, query: PublicFuelRadiusRequest | PublicFuelViewportRequest):
    p = FuelStatisticsPoint
    distance = distance_expression(p.latitude, p.longitude, query.latitude, query.longitude)
    points = select(p.station_key, p.name, p.brand_name, p.address, p.latitude, p.longitude, p.price,
                    distance.label("distance_m")).where(
        p.source == OPINET, p.generated_at == fixed_generation(generated_at), p.product_code == query.product_code,
        p.price > 0, cast(p.price, String).not_in(("NaN", "Infinity", "-Infinity")),
    )
    if isinstance(query, PublicFuelViewportRequest):
        b = query.bounds
        points = points.where(p.longitude.between(b.west, b.east), p.latitude.between(b.south, b.north))
    else:
        points = points.where(*circle_bounds_conditions(p, query.latitude, query.longitude, 5000), distance <= 5000)

    filters = FuelStationFilters(brands=tuple(query.brands), **{flag: getattr(query, flag) for flag in FLAG_COLUMNS})
    conditions = filters.station_conditions()
    if conditions:
        points = points.join(FuelStation, station_for_point()).where(*conditions)
    eligible = points.cte("area_stations")
    if query.near_min is not None:
        minimum = select(func.min(eligible.c.price)).scalar_subquery()
        eligible = select(eligible).where(eligible.c.price <= minimum + query.near_min).cte("near_min_stations")

    def order(rows):
        return rows.c.price, rows.c.distance_m, rows.c.station_key

    total = select(func.count().label("station_count")).select_from(eligible).cte("total")
    page = select(eligible).order_by(*order(eligible)).limit(100).offset(query.offset).cte("page")
    # 마지막 페이지를 넘긴 경우에도 전체 개수 한 행을 보존한다.
    return select(total, page).select_from(total.outerjoin(page, true())).order_by(*order(page))


async def public_fuel_page(session: AsyncSession, query: PublicFuelRadiusRequest | PublicFuelViewportRequest):
    metadata = await collection_metadata(session)
    product = PublicFuelPageProduct(product_code=query.product_code, product_name=PRODUCT_NAMES[query.product_code],
                                    station_count=None, ranked_stations=[])
    if metadata.generated_at is not None:
        rows = (await session.execute(fuel_page_statement(metadata.generated_at, query))).mappings()
        for row in rows:
            product.station_count = row["station_count"]
            if row["station_key"] is not None:
                product.ranked_stations.append(FuelSearchStation(**{**row, "distance_m": round(row["distance_m"], 2)}))
    return PublicFuelPageResponse(search_area=query.search_area, collection=metadata, products=[product])
