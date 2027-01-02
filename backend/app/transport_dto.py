"""교통 상태 서비스의 호환 응답. 원문과 비공개 열이 섞이면 거부한다."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool


class PageMeta(BaseModel):
    page_size: int
    next_cursor: str | None = None
    total: int | None = None


class Meta(BaseModel):
    duration_ms: int
    request_id: str
    page: PageMeta | None = None
    cluster: None = None


PriceHistoryUnavailableReason = Literal[
    "disabled",
    "not_configured",
    "upstream_not_found",
    "upstream_unsupported",
    "request_rejected",
    "upstream_no_collection",
    "upstream_timeout",
    "upstream_unavailable",
    "upstream_rejected",
    "upstream_contract",
]


class _StateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StateCoordinate(_StateModel):
    lon: float = Field(ge=-180.0, le=180.0)
    lat: float = Field(ge=-90.0, le=90.0)


class StateAddress(_StateModel):
    road: str | None = None
    jibun: str | None = None
    bjd_code: str | None = None


class FuelPriceState(_StateModel):
    product_key: str
    product_code: str
    product_name: str | None = None
    price: float | None
    unit: Literal["KRW/L"] = "KRW/L"
    provider_updated_at: AwareDatetime | None = None
    collected_at: AwareDatetime


class FuelStationState(_StateModel):
    feature_id: str
    kind: Literal["place"] = "place"
    category: str
    marker_icon: str
    marker_color: str
    name: str
    natural_key: str
    coord: StateCoordinate | None
    address: StateAddress
    phone: str | None = None
    brand_code: str | None = None
    brand_name: str | None = None
    is_self: bool | None = None
    is_24h: bool | None = None
    has_carwash: bool | None = None
    has_maintenance: bool | None = None
    has_cvs: bool | None = None
    lpg_available: bool | None = None
    prices: list[FuelPriceState]
    source_last_seen_at: AwareDatetime


class RestAreaFuelLinkState(_StateModel):
    method: Literal[
        "name_route_code",
        "name_only",
        "name_prefix_route_code",
        "ambiguous",
        "route_conflict",
        "shared_station",
        "no_match",
    ]
    confidence: float = Field(ge=0.0, le=1.0)
    station_codes: list[str]
    candidates: list[str] = Field(default_factory=list)


class RestAreaState(_StateModel):
    feature_id: str
    kind: Literal["place"] = "place"
    category: str
    marker_icon: str
    marker_color: str
    name: str
    natural_key: str
    route_name: str | None = None
    direction: str | None = None
    coord: StateCoordinate | None
    address: StateAddress
    phone: str | None = None
    has_gas_station: bool | None = None
    has_lpg_station: bool | None = None
    has_ev_charger: bool | None = None
    fuel_link: RestAreaFuelLinkState | None = None


class RestAreaMenuItemState(_StateModel):
    name: str
    price: int | None
    tags: list[Literal["best", "premium", "recommended"]]
    season: Literal["all_year", "summer", "winter"] | None = None


class RestAreaStationPairState(_StateModel):
    feature_id: str
    name: str
    distance_m: float = Field(ge=0.0)
    confidence: float = Field(ge=0.0, le=1.0)
    method: str
    automatic: bool


class RestAreaMenuRecommendationState(_StateModel):
    name: str
    matched: StrictBool


class RestAreaFoodState(_StateModel):
    feature_id: str
    rest_area_name: str
    natural_key: str
    coord: StateCoordinate | None
    std_rest_code: str
    ex_name: str
    route_code: str | None = None
    route_name: str | None = None
    direction_code: Literal["up", "down"] | None = None
    link_method: Literal["name_exact", "name_merged"]
    link_confidence: float = Field(ge=0.0, le=1.0)
    menu_count: int = Field(ge=0)
    price_min: int | None = None
    price_median: int | None = None
    price_max: int | None = None
    menus: list[RestAreaMenuItemState] = Field(default_factory=list)
    menu_recommendations: list[RestAreaMenuRecommendationState] = Field(
        default_factory=list, max_length=3
    )
    recommended_menus: list[str] = Field(default_factory=list, max_length=3)
    featured: list[RestAreaMenuItemState]
    seasonal: list[RestAreaMenuItemState]
    menu_updated_on: date | None = None
    source_collected_at: AwareDatetime
    attribution: Literal["한국도로공사"] = "한국도로공사"
    stations: list[RestAreaStationPairState] = Field(default_factory=list)


class RestAreaFuelPriceState(_StateModel):
    feature_id: str
    kind: Literal["price"] = "price"
    service_area_code: str
    service_area_name: str | None = None
    std_rest_code: str | None = None
    route_code: str | None = None
    route_name: str | None = None
    direction: str | None = None
    oil_company: str | None = None
    phone: str | None = None
    address: str | None = None
    gasoline_price: int | None = None
    diesel_price: int | None = None
    lpg_price: int | None = None
    unit: Literal["KRW/L"] = "KRW/L"
    observed_at: AwareDatetime


class HighwayIncidentState(_StateModel):
    feature_id: str
    kind: Literal["notice"] = "notice"
    category: str
    marker_icon: str
    marker_color: str
    title: str
    notice_type: str
    natural_key: str
    occurred_at: AwareDatetime | None = None
    incident_type: str | None = None
    incident_type_code: str | None = None
    process_status: str | None = None
    process_status_code: str | None = None
    route_no: str | None = None
    route_name: str | None = None
    direction: str | None = None
    point_name: str | None = None
    message: str | None = None
    congestion_length: float | None = None
    coord: StateCoordinate | None


class AirportState(_StateModel):
    feature_id: str
    kind: Literal["place"] = "place"
    category: str
    marker_icon: str
    marker_color: str
    name: str
    name_english: str
    iata_code: str
    icao_code: str | None = None
    municipality: str | None = None
    coord: StateCoordinate | None
    address: StateAddress


class TransportJoinStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["ok", "degraded", "unavailable"]
    reason: Literal["below_min_rate", "no_matches", "not_measured"] | None = None
    joined_dataset: Literal["transport.rest_areas"] = "transport.rest_areas"
    total: int | None = None
    matched: int | None = None
    ambiguous: int | None = None
    unmatched: int | None = None
    rate: float | None = None
    min_rate: float | None = None
    measured_at: AwareDatetime | None = None


class TransportFreshness(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset: str
    generation: str
    source_collected_at: AwareDatetime | None
    loaded_at: AwareDatetime
    age_seconds: int
    max_age_seconds: int
    stale: bool
    item_count: int
    join: TransportJoinStatus | None = None


class FuelStationOut(FuelStationState):
    distance_m: float | None = None


class RestAreaOut(RestAreaState):
    distance_m: float | None = None
    fuel_prices: list[RestAreaFuelPriceState] = Field(default_factory=list)


class HighwayIncidentOut(HighwayIncidentState):
    distance_m: float | None = None


class AirportOut(AirportState):
    distance_m: float | None = None


class FuelStationListData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[FuelStationOut]
    truncated: bool
    freshness: TransportFreshness


class RestAreaListData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[RestAreaOut]
    truncated: bool
    freshness: TransportFreshness
    fuel_price_freshness: TransportFreshness | None


class HighwayIncidentListData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[HighwayIncidentOut]
    truncated: bool
    freshness: TransportFreshness


class AirportListData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[AirportOut]
    truncated: bool
    freshness: TransportFreshness


class FuelStationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: FuelStationListData
    meta: Meta


class RestAreaListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: RestAreaListData
    meta: Meta


class HighwayIncidentListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: HighwayIncidentListData
    meta: Meta


class AirportListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: AirportListData
    meta: Meta


class PairedRestAreaFood(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confidence: float = Field(ge=0.0, le=1.0)
    method: str
    distance_m: float
    rest_area: RestAreaFoodState


class FuelStationDetailData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: FuelStationOut
    freshness: TransportFreshness
    rest_area_food: PairedRestAreaFood | None = None
    food_freshness: TransportFreshness | None = None


class RestAreaDetailData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: RestAreaOut
    freshness: TransportFreshness
    fuel_price_freshness: TransportFreshness | None
    food: RestAreaFoodState | None = None
    food_freshness: TransportFreshness | None = None


class HighwayIncidentDetailData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: HighwayIncidentOut
    freshness: TransportFreshness


class AirportDetailData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: AirportOut
    freshness: TransportFreshness


class FuelStationDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: FuelStationDetailData
    meta: Meta


class RestAreaDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: RestAreaDetailData
    meta: Meta


class HighwayIncidentDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: HighwayIncidentDetailData
    meta: Meta


class AirportDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: AirportDetailData
    meta: Meta


class PriceHistoryPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_key: str
    product_code: str
    product_name: str | None
    price: float | None
    provider_updated_at: AwareDatetime | None
    observed_at: AwareDatetime
    collected_at: AwareDatetime | None


class PriceHistoryBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["available", "unavailable"]
    reason: PriceHistoryUnavailableReason | None
    generated_at: AwareDatetime | None
    source_collected_at: AwareDatetime | None
    source_status: Literal["ok", "stale"] | None
    has_more: bool
    next_cursor: str | None
    truncated: bool
    items: list[PriceHistoryPoint]


class FuelStationPriceHistoryData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feature_id: str
    natural_key: str
    current_prices: list[FuelPriceState]
    history: PriceHistoryBlock
    freshness: TransportFreshness


class ServiceStationPriceHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: FuelStationPriceHistoryData
    meta: Meta


class UnobservedFuelEvaluation(_StateModel):
    """`unknown`이면 판정하지 못했다는 뜻이다. 소비자는 아무것도 숨기지 않는다."""

    status: Literal["ok", "unknown"]
    reason: Literal["no_collection", "collection_stale", "insufficient_history"] | None
    threshold_days: int = Field(description="전국을 다 모은 KST 날짜로 센다. 이 수를 넘게 나오지 않은 주유소가 대상이다.")
    last_full_collection_at: AwareDatetime | None
    evaluated_at: AwareDatetime
    item_count: int = Field(ge=0, description="`items`의 수. 받은 수와 다르면 응답을 버린다.")
    undetermined_count: int = Field(ge=0, description="`undetermined`의 수. 받은 수와 다르면 응답을 버린다.")


class UnobservedFuelStation(_StateModel):
    feature_id: str
    natural_key: str = Field(description="오피넷 주유소 ID(uni_id)")
    name: str
    last_seen_at: AwareDatetime


class UndeterminedFuelStation(UnobservedFuelStation):
    reason: Literal["region_not_collected", "mass_disappearance"]


class UnobservedFuelStationsData(_StateModel):
    evaluation: UnobservedFuelEvaluation
    items: list[UnobservedFuelStation] = Field(description="숨기고 '운영 여부 확인 필요'로 표시할 주유소.")
    undetermined: list[UndeterminedFuelStation] = Field(description="오래 안 나왔지만 판정하지 못한 주유소. 숨기지 않는다.")


class UnobservedFuelStationsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: UnobservedFuelStationsData
    meta: Meta


class FerryPortOut(_StateModel):
    port_key: str = Field(description="Map 장소의 `transport_ref.port_key`와 같다. 시간표 경로에도 이 값을 쓴다.")
    feature_id: str = Field(
        description="장소 번호(소문자 UUID). Map에 있던 항구는 Map의 번호이고, 한 번 정해지면 바뀌지 않는다.")
    previous_feature_ids: list[str] = Field(
        description="같은 항구를 가리키던 옛 번호. 옛 번호로 저장한 항구도 이 값으로 찾는다. 없으면 빈 목록.")
    name: str
    category: str
    coord: StateCoordinate | None = Field(description="확인한 승선 위치가 없으면 null. 어림한 좌표를 주지 않는다.")
    coord_source: str | None
    address: StateAddress
    has_departures: bool | None = Field(description="저장된 날짜에 출발편이 있는가. 시간표를 받은 적이 없으면 null.")
    retired_at: AwareDatetime | None = Field(
        description="원천 목록에서 사라진 항구를 마지막으로 본 시각. 지금도 있으면 null. 전체 목록에만 나오고 영역·근처 검색에는 없다.")
    distance_m: float | None = None


class FerryPortListData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[FerryPortOut]
    truncated: bool
    freshness: TransportFreshness


class FerryPortListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: FerryPortListData
    meta: Meta


class FerryDestination(_StateModel):
    port_name: str
    fare_krw: int | None = Field(description="원천이 0이거나 비어 있으면 null. 무료라는 뜻이 아니다.")


class FerryDeparture(_StateModel):
    departure_time: AwareDatetime
    vessel_name: str | None
    destinations: list[FerryDestination] = Field(description="이름순이다. 기항 순서가 아니다.")
    forecast_status: Literal["not_operating", "operating", "unknown"] = Field(
        description="그날 운항예보가 말한 이 편의 운항 여부. 항구·배 이름·출발 시각이 모두 같은 예보가 하나일 때만 값이 있고, 그 밖에는 모두 "
                    "`unknown`이다. `unknown`은 정상 운항이라는 뜻이 아니다. 실제 운항 결과도 아니다.")
    forecast_reason: str | None = Field(description="예보가 준 비운항·통제 사유(원문). `not_operating`일 때만 있다.")
    vehicle_capacity: int | None = Field(
        description="면허에 적힌 차량 적재 가능 대수. 그날 남은 자리가 아니다. 선박번호가 같은 면허가 없거나 값이 갈리면 null이다.")
    booking_url: str | None = Field(description="울릉도·독도 편의 예약 사이트. 파일에 적힌 배일 때만 있다.")


class FerryNotice(_StateModel):
    title: str
    provider: str
    url: str
    checked_on: date = Field(description="사람이 안내 페이지를 확인한 날. 금액과 자격은 해마다 바뀌므로 안내 페이지에서 확인한다.")


class FerryTimetableData(_StateModel):
    port_key: str
    feature_id: str = Field(
        description="장소 번호(소문자 UUID). Map에 있던 항구는 Map의 번호이고, 한 번 정해지면 바뀌지 않는다.")
    previous_feature_ids: list[str] = Field(
        description="같은 항구를 가리키던 옛 번호. 옛 번호로 저장한 항구도 이 값으로 찾는다. 없으면 빈 목록.")
    port_name: str
    service_date: date
    status: Literal["available", "no_departures", "not_collected"] = Field(
        description="`no_departures`는 원천이 준 출발편이 0개, `not_collected`는 그 날짜를 아직 받지 못했다는 뜻이다.")
    collected_at: AwareDatetime | None
    stale: bool = Field(description="받은 지 오래됐는가. 오늘은 30시간, 내일 이후는 8일이 기준이다.")
    source_name: str | None
    operation_status_basis: Literal["timetable_only"] = Field(
        description="계획 시간표뿐이고 실제 운항·결항은 모른다. '운항 중'으로 표시하지 않는다.")
    forecast_collected_at: AwareDatetime | None = Field(
        description="`service_date`의 운항예보를 받은 시각. 예보는 아침에 그날 것만 받는다. null이면 그날 예보가 없고 모든 출발편이 `unknown`이다.")
    forecast_source_name: str | None
    notices: list[FerryNotice] = Field(description="이 시간표의 편에 해당할 수 있는 공식 안내 링크. 없으면 빈 목록이다.")
    departures: list[FerryDeparture]


class FerryRouteStopOut(_StateModel):
    order: int
    port_code: str
    port_name: str
    stops_forward: bool | None = Field(description="갈 때 서는가. 원천이 적지 않으면 null.")
    stops_reverse: bool | None = Field(description="올 때 서는가. 원천이 적지 않으면 null.")


class FerryMonthlyOut(_StateModel):
    provider_id: str
    source: str
    scope: Literal["port", "route"] = Field(description="출발 항구의 통계인가 면허항로의 통계인가.")
    code: str = Field(
        description="`scope`에 따라 KOMSA 기항지 코드나 면허항로 코드다. 한 항구의 코드가 둘이면 `+`로 이어 적고 값은 더한 것이다.")
    month: str = Field(description="YYYYMM")
    collected_at: AwareDatetime = Field(description="이 통계를 실제로 받은 시각. 이어 쓴 값이면 옛 시각이다.")
    planned_sailings: int | None
    operated_sailings: int | None
    operated_ratio: float | None = Field(
        description="계획한 편에 견준 운항한 편의 비율. Transport가 계산한다. 나머지가 모두 결항은 아니다. 계획이 적으면 크게 흔들리므로 편수와 "
                    "함께 보여 준다. 계획이 없으면 null.")
    weather_cancellations: int | None = Field(
        description="원천이 적은 기상특보 취소 건수. 계획과 운항의 차이와 크게 다르고, 항구와 항로의 통계끼리도 다르다. 그 달의 모든 줄이 0이면 "
                    "세지 않은 달로 보고 null로 준다(2025-08과 2025-09의 항구 통계). null은 취소가 없었다는 뜻이 아니다.")


class FerryServiceOut(_StateModel):
    name: str | None
    operating_route_code: str | None = Field(description="면허항로 안에서만 구분된다. 임시 항로에는 없다.")
    stops: list[FerryRouteStopOut] = Field(description="기항 순서대로다.")


class FerryRouteOut(_StateModel):
    source: str
    licensed_route_code: str
    licensed_route_name: str | None
    recently_operated: Literal[True] | None = Field(
        description="항로 통계의 최근 열두 달(`latest_month.route`까지)에 운항한 기록이 있으면 true. null은 모른다는 뜻이고 쉬는 항로라는 뜻이 아니다. "
                    "항로 통계를 아직 받지 않았으면 모두 null이다.")
    monthly: list[FerryMonthlyOut] = Field(description="이 면허항로의 월별 통계. 최근 달부터다.")
    services: list[FerryServiceOut] = Field(
        description="기항 순서에 이 항구가 적힌 운항항로. 원천 목록에는 지금 다니지 않는 것도 있다. 기항 순서가 같은 것은 하나만 준다.")


class FerryStatisticsMonths(_StateModel):
    port: str | None = Field(description="항구 통계가 있는 가장 최근 달(YYYYMM).")
    route: str | None = Field(description="항로 통계가 있는 가장 최근 달(YYYYMM).")


class FerryFacilityOut(_StateModel):
    provider_id: str
    source: str
    reference_date: date | None = Field(description="자료의 기준일. 오래된 자료라 지금과 다를 수 있다.")
    name: str
    route_name: str
    stop_order: int | None
    branch_name: str | None
    berth_type: str | None
    residence_type: str | None
    facility_type: str | None = Field(description="대합실, 여객터미널 등 원천의 글 그대로다.")
    facility_capacity: int | None
    ticket_office: str | None = Field(description="매표소 유무. 원천의 글 그대로이고 비어 있으면 null이다.")
    vessel_names: list[str]


class FerrySupplementTimes(_StateModel):
    routes: AwareDatetime | None
    port_monthly: AwareDatetime | None = Field(
        description="항구 통계를 실제로 받은 시각. 원천이 비거나 거절해 직전 자료를 이어 쓰면 옛 시각이 남는다.")
    route_monthly: AwareDatetime | None = Field(description="항로 통계를 실제로 받은 시각. 뜻은 항구 통계와 같다.")
    facilities: AwareDatetime | None


class FerrySupplementData(_StateModel):
    port_key: str
    port_name: str
    routes: list[FerryRouteOut] = Field(
        description="기항 순서에 이 항구가 적힌 면허항로. 지금 다닌다는 뜻은 아니다. 최근 운항 기록이 있는 항로(`recently_operated`)가 먼저다. "
                    "KOMSA 기항지 코드가 확인된 항구에만 있다.")
    monthly: list[FerryMonthlyOut] = Field(description="이 항구에서 떠난 편의 월별 통계. 최근 달부터다.")
    latest_month: FerryStatisticsMonths = Field(description="통계의 기준 월. 원천이 몇 달씩 늦으므로 화면에 함께 적는다.")
    facilities: list[FerryFacilityOut] = Field(description="항로와 항구 이름이 모두 같은 시설만 준다.")
    collected_at: FerrySupplementTimes = Field(description="자료마다 받은 시각. 아직 받지 않았으면 null이다.")


class FerrySupplementResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: FerrySupplementData
    meta: Meta


class FerryTimetableResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: FerryTimetableData
    meta: Meta


class TransportDatasetStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset: str
    loaded: bool
    freshness: TransportFreshness | None
    error: str | None = None


class TransportStatusData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    store: Literal["ok"]
    datasets: list[TransportDatasetStatus]


class TransportStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: TransportStatusData
    meta: Meta
