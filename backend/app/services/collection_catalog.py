"""수집 일정의 기본 cron과 수집 화면의 설명. Dagster 일정과 관리 화면이 함께 읽는 정본이다.

`tests/test_ops_collections.py`가 공용 검사(`check_collections`)로 빠진 일정과 빈 칸을 막는다. 모르는 값은 `TO_CONFIRM`으로 적고
`_TO_CONFIRM` 목록에 넣는다. 이용 조건과 원천 갱신 주기는 2026-12-23에 공공데이터포털의 각 페이지에서 확인했다.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from kortravelcommon.collection_spec import (
    INTERNAL,
    NOT_REQUIRED,
    TO_CONFIRM,
    Cadence,
    CollectionCatalog,
    CollectionSpec,
    EditRule,
    LoopCollection,
    Quota,
    Recommendation,
    SensorCollection,
)

from app.core.config import get_settings
from app.services.airport_departure import INTERVAL as AIRPORT_DEPARTURE_INTERVAL
from app.services.airport_departure import PARTS as AIRPORT_DEPARTURE_PARTS
from app.services.ev_status import INTERVAL as EV_STATUS_INTERVAL
from app.services.supplement_collection import SPACES_DAILY_CALLS

#: 사건 돌발·소통·주차를 5분마다 받는다. 정각의 다른 작업을 피해 1분에 시작한다.
REALTIME_INTERVAL_MINUTES = 5
REALTIME_PHASE_MINUTES = 1
#: KST 00:33, 06:07, 12:14, 18:48이 정기 회차다. 각 회차 뒤에 조건부 재시도 시각을 둔다(`definitions.FUEL_RETRY_OFFSETS`).
#: 조합에 딸려 온 시각(00:07, 01:03 등)은 `_fuel_tick_should_run`이 버린다. 새 schedule을 더하면 Manager의 배포 허용 목록도 바꿔야 한다.
FUEL_CRON = "3,7,14,22,29,33,48 0,1,3,6,7,9,12,13,15,18,19,20,22 * * *"
HIGHWAY_RETENTION_SCHEDULE_CRON = "20 4 * * *"
PARKING_ARCHIVE_SCHEDULE_CRON = "10 5 * * *"
#: 전기차 충전소의 정기 시각.
EV_REGULAR_CRON = "22 2 8 * *"
#: 날짜 범위의 마지막 날을 `definitions._mobility_last_day`가 읽는다.
MOBILITY_CRONS = {
    "parking": "10 2 5 * *",
    # 이어받는 두 자료는 며칠 동안 매일 부른다. 이달 자료가 게시됐으면 공급자를 부르지 않고 끝낸다.
    "parking-live": "20 19 6-9 * *",
    "shelters": "10 2 7 * *",
    # 정기는 매월 8일 02:22 한 번이다. 나머지 시각은 충전기 상태가 끊겼을 때만 하루 한 번 받는다(`definitions._ev_tick_should_run`).
    # EV 복구는 유가 조건부 재시도(06:22·07:22·09:22)와 겹칠 수 있다.
    "ev": "22 * * * *",
    # 운항상태에는 떠난 배만 나오는 것으로 보여 마지막 배가 떠난 뒤에 받는다(2026-12-24 소유자 승인).
    "ferry": "20 22 9-15 * *",
    # 날마다 두 척씩 돈다.
    "specs": "30 5 * * *",
    "forecast": "0 7 * * *",
    "airport-bus": "10 2 10 * *",
    "park-parking": "10 2 11 * *",
    "ferry-stops": "10 2 12 * *",
    "ferry-monthly": "10 2 13 * *",
    "small-ferry": "10 2 14 * *",
    "ferry-license": "10 2 15 * *",
    "ferry-facility": "10 2 16 * *",
    "ferry-booking": "10 2 17 * *",
    # 쉰 쪽을 둘씩 받아 십 분쯤 걸린다. 하루 800번쯤이고 한도는 10,000번이다. 유가와 한 번에 하나만 돌므로(`definitions._FUEL_TAGS`)
    # 30분 상한까지 돌아도 유가 정기 회차 전에 끝나는 시각만 쓴다. 18:37은 18:48 회차를 미룰 수 있어 뺀다.
    "parking-spaces": "37 6-17,19-22 * * *",
}

_FREE = "이용허락범위 제한 없음"
_REALTIME = "실시간(포털 표시)"
_ONCE = "수시(1회성)"
_NO_CYCLE = "정해진 주기 없음"
_PORTAL = "https://www.data.go.kr/data/"
_KRIC_DOCS = "https://data.kric.go.kr/rips/M_01_01/detail.do?id=1294"
_EX = "https://data.ex.co.kr"
_EX_APPLY = "https://data.ex.co.kr/openapi/apikey/requestKey"

_TIME = frozenset({"time"})
#: 간격은 코드의 신선도 기준과 함께 정해져 있어 시각만 바꾼다.
_TIME_ONLY = EditRule(editable=_TIME)
#: 좌표가 없는 곳만 찾는다. 늦게 돌아도 오래된 자료로 판정하는 곳이 없다.
_PLACE_EDIT = EditRule(editable=_TIME | {"interval"}, min_interval=timedelta(days=1), max_interval=timedelta(days=7))
_MONTHLY_LOCK = EditRule(locked_reason="달마다 정한 날에 차례로 받고, 마지막 날에 끝났는지 확인한다")


def _portal(data_id: str, kind: str = "openapi") -> str:
    return f"{_PORTAL}{data_id}/{kind}.do"


def _spec(schedule: str, label: str, kind: str, provides: str, cron: str, reason: str, *, text: str | None = None,
          owner: bool = False, api: str | None = None, **rest: Any) -> tuple[str, CollectionSpec]:
    """`api`는 공공데이터포털의 API 번호다. 설명과 이용 신청이 같은 페이지다."""
    if kind != INTERNAL:
        page = _portal(api) if api else None
        rest = {"source_update": _REALTIME if api else TO_CONFIRM, "terms": _FREE if api else TO_CONFIRM,
                "quota": Quota(daily_limit=TO_CONFIRM), "apply_url": page, "docs_url": page, **rest}
    return cron, CollectionSpec(
        schedule=f"{schedule}_job_schedule", label=label, kind=kind, provides=provides,
        recommended=Recommendation(cron=cron, reason=reason, text=text, decided_by_owner=owner), **rest)


_NO_QUOTA = Quota(daily_limit=NOT_REQUIRED)
#: 공공데이터포털에서 키 없이 받는 파일.
_PUBLIC_FILE = dict(source_update="연간", quota=_NO_QUOTA, apply_url=NOT_REQUIRED, edit=_MONTHLY_LOCK)
_KOMSA_QUOTA = Quota(daily_limit=lambda: get_settings().komsa_daily_call_limit)

_ENTRIES = (
    _spec("realtime_collection", "공항 주차와 고속도로 실시간", "realtime", "공항 주차 대수와 요금, 고속도로 소통과 돌발",
          f"{REALTIME_PHASE_MINUTES}-59/{REALTIME_INTERVAL_MINUTES} * * * *", "실시간 자료이고 1분 안팎에 끝난다.",
          api="15158681", source="한국공항공사, 인천국제공항공사, 한국도로공사",
          edit=EditRule(locked_reason="실시간 화면과 지연 판정이 5분 간격을 기준으로 한다")),
    _spec("fuel_collection", "전국 주유소 유가", "price", "주유소와 충전소의 위치, 유종별 가격", FUEL_CRON,
          "하루 네 번 정해진 시각에 받는다(소유자 결정).",
          regular_cron=("33 0 * * *", "7 6 * * *", "14 12 * * *", "48 18 * * *"),
          text="하루 4번 00:33, 06:07, 12:14, 18:48, 지역 목록 부족 또는 회차 누락 시 15분, 1시간 15분, 3시간 15분 뒤 다시 확인", owner=True,
          source="한국석유공사 오피넷", quota=_NO_QUOTA, apply_url=NOT_REQUIRED,
          docs_url="https://www.opinet.co.kr/searRgSelect.do"),
    _spec("kric_timetable_collection", "도시철도 시간표", "timetable", "도시철도 역마다 요일별 열차 시각", "0 * * * *",
          "날마다 고르게 나눠 받는다. 시간표는 드물게 바뀐다(소유자 결정).", owner=True,
          source="국가철도공단 철도산업정보센터, 부산교통공사", source_update=_NO_CYCLE,
          apply_url=_KRIC_DOCS, docs_url=_KRIC_DOCS, cadence=Cadence(every="노선마다 7일에 한 번", mode="check")),
    _spec("kric_route_collection", "도시철도 노선 순서", "reference", "도시철도 노선마다 역의 순서", "50 21 12-16 1,4,7,10 *",
          "노선은 드물게 바뀐다. 첫날 받지 못한 노선만 다음 날 다시 받는다(소유자 결정).", owner=True,
          source="국가철도공단 철도산업정보센터", source_update=_NO_CYCLE, apply_url=_KRIC_DOCS, docs_url=_KRIC_DOCS,
          cadence=Cadence(every="3개월에 한 번", mode="retry")),
    _spec("rail_reference_collection", "철도역 기준정보", "reference", "도시철도와 일반철도 역의 이름, 위치, 노선", "0 3 * * *",
          "한국 날짜로 마지막 성공일부터 15일이 지난 자료만 받는다.", source="국가철도공단 철도산업정보센터", source_update=_NO_CYCLE,
          apply_url=_KRIC_DOCS, docs_url=_KRIC_DOCS, cadence=Cadence(every="15일에 한 번", mode="check"), edit=_TIME_ONLY),
    _spec("general_rail_timetable_collection", "일반철도 시간표", "timetable", "KTX와 일반열차의 역별 출발, 도착 시각",
          "30 2 * * *", "한국 날짜로 마지막 성공일부터 3일 뒤 갱신한다. 실패하면 다음 날 다시 시도한다.", owner=True, api="15098552", source="국토교통부 TAGO",
          cadence=Cadence(every="3일에 한 번", mode="check")),
    _spec("rail_amenity_collection", "역 편의시설", "reference", "도시철도 역의 승강기, 화장실, 수유실 같은 편의시설",
          "20 4 2-8 1,7 *", "반년에 한 번 바뀐 파일만 받는다(소유자 결정).", owner=True, source="도시철도 운영기관, 철도산업정보센터",
          quota=_NO_QUOTA, apply_url=NOT_REQUIRED, docs_url="https://data.kric.go.kr",
          cadence=Cadence(every="6개월에 한 번", mode="retry")),
    _spec("ferry_timetable_collection", "여객선 시간표", "timetable", "항로마다 출항 시각, 배 이름, 요금", "15 2-22/4 * * *",
          "유가 정기 수집과 시작 시각을 달리한다(소유자 결정).", owner=True, api="15098523", source="국토교통부 TAGO"),
    _spec("maritime_reference_collection", "해운 기준정보", "reference", "여객선 터미널, 항구, 배 종류", "12 4 */3 * *",
          "03:00에 시작하던 다른 작업과 겹치지 않는다(소유자 결정).", owner=True, api="15098523", source="국토교통부 TAGO, 해양수산부"),
    _spec("vadahub_reference_collection", "도선과 여객터미널 위치", "reference", "여객터미널, 도선장과 도선 항로의 위치",
          "15 3 * * *", "7일이 지난 자료만 다시 받고 3분 안에 끝난다.", source="해양수산부", source_update=_ONCE, terms=_FREE,
          quota=_NO_QUOTA, apply_url=NOT_REQUIRED, docs_url=_portal("15148558", "fileData"),
          cadence=Cadence(every="7일에 한 번", mode="check"), edit=_TIME_ONLY),
    _spec("bus_reference_collection", "버스터미널 기준정보", "reference", "고속버스와 시외버스 터미널의 이름과 위치", "30 3 * * *",
          "사흘이 지난 자료만 다시 받는다.", api="15098522", source="국토교통부 TAGO",
          cadence=Cadence(every="3일에 한 번", mode="check"), edit=_TIME_ONLY),
    _spec("rest_area_reference_collection", "휴게소 기준정보", "reference", "고속도로 휴게소의 이름, 위치, 편의시설", "40 3 * * *",
          "한 번 호출하고 1분 안에 끝난다.", source="한국도로공사", apply_url=_EX_APPLY, docs_url=_EX, edit=_TIME_ONLY),
    _spec("rest_area_food_collection", "휴게소 먹거리", "price", "휴게소의 메뉴와 가격, 대표 메뉴", "50 3 * * *",
          "하루 한 번이면 충분하고 1분이면 끝난다.", source="한국도로공사", apply_url=_EX_APPLY, docs_url=_EX, edit=_TIME_ONLY),
    _spec("rest_area_fuel_price_collection", "휴게소 주유소 유가", "price", "고속도로 휴게소 주유소의 유종별 가격", "25 */4 * * *",
          "1분이면 끝난다.", source="한국도로공사", apply_url=_EX_APPLY, docs_url=_EX, edit=_TIME_ONLY),
    _spec("place_location_collection", "장소 위치 찾기(VWorld)", "place", "좌표가 없는 항구와 터미널의 위치 후보", "30 4 * * *",
          "좌표가 없는 곳만 찾는다.", source="국토교통부 브이월드", apply_url="https://www.vworld.kr/dev/v4apiRefer.do",
          docs_url="https://www.vworld.kr/dev/v4apiRefer.do", edit=_PLACE_EDIT,
          quota=Quota(daily_limit=TO_CONFIRM, daily_share=lambda: get_settings().place_location_max_calls_per_day)),
    _spec("kakao_place_location_collection", "장소 위치 찾기(카카오)", "place", "좌표가 없는 곳의 위치 후보", "30 6 * * *",
          "좌표가 없는 곳만 찾는다.", source="카카오", apply_url="https://developers.kakao.com/docs/ko/kakaomap/common",
          docs_url="https://developers.kakao.com/docs/ko/kakaomap/rest-api", edit=_PLACE_EDIT,
          quota=Quota(daily_limit=TO_CONFIRM, daily_share=lambda: get_settings().kakao_place_max_calls_per_day)),
    _spec("public_parking_reference", "공영주차장", "place", "전국 공영주차장의 위치, 요금, 운영 시간", "45 4 4 * *",
          "원천이 반년에 한 번 바뀐다.", source="지방자치단체(전국주차장정보표준데이터)", source_update="반기", quota=_NO_QUOTA,
          apply_url=NOT_REQUIRED, docs_url=_portal("15012896", "standard"), edit=_MONTHLY_LOCK),
    _spec("mobility_parking_collection", "주차장 시설", "place", "주차장의 위치와 시설", MOBILITY_CRONS["parking"],
          "그날 혼자 돈다.", source="한국교통안전공단", source_update=_ONCE, terms=_FREE, quota=_NO_QUOTA,
          apply_url=NOT_REQUIRED, docs_url=_portal("15134478", "fileData"), edit=_MONTHLY_LOCK),
    _spec("mobility_parking_live_collection", "주차장 운영 정보", "place", "주차장의 요금과 운영 시간",
          MOBILITY_CRONS["parking-live"], "한 시간 넘게 걸려 새벽 작업을 피해 저녁에 받는다(소유자 결정).", owner=True,
          api="15099883", source="한국교통안전공단", cadence=Cadence(every="한 달에 한 번", mode="resume")),
    _spec("mobility_shelters_collection", "졸음쉼터", "place", "고속도로와 국도 졸음쉼터의 위치와 시설", MOBILITY_CRONS["shelters"],
          "원천이 한 해에 한 번 바뀐다.", source="한국도로공사(전국졸음쉼터표준데이터)", source_update="연간", quota=_NO_QUOTA,
          apply_url=NOT_REQUIRED, docs_url=_portal("15028203", "standard"), edit=_MONTHLY_LOCK),
    _spec("mobility_ev_collection", "전기차 충전소", "place", "충전소의 위치, 충전기 종류, 이용 시간", MOBILITY_CRONS["ev"],
          "15분 안에 끝난다. 충전기 상태가 끊기면 하루 한 번까지 다시 받는다(소유자 결정).", owner=True, regular_cron=EV_REGULAR_CRON,
          api="15076352", source="한국환경공단", terms="공공저작물 출처표시(제1유형)"),
    _spec("mobility_ferry_collection", "여객선 운항", "timetable", "여객선의 운항 일정과 상태", MOBILITY_CRONS["ferry"],
          "그날 배가 모두 떠난 뒤에 받는다(소유자 결정). 호출 한도가 작아 나눠 받는다.", owner=True, api="15142302", source="한국해양교통안전공단", quota=_KOMSA_QUOTA,
          cadence=Cadence(every="한 달에 한 번", mode="resume"), edit=_MONTHLY_LOCK),
    _spec("mobility_specs_collection", "여객선 제원", "reference", "여객선의 크기, 정원, 속력", MOBILITY_CRONS["specs"],
          "하루에 두 척씩 받는다(소유자 결정).", owner=True, api="15142290", source="한국해양교통안전공단", quota=_KOMSA_QUOTA),
    _spec("mobility_forecast_collection", "여객선 운항 예보", "forecast", "다음 날 여객선이 뜨는지의 예보", MOBILITY_CRONS["forecast"],
          "1분 안에 끝난다.", api="15144520", source="한국해양교통안전공단", quota=_KOMSA_QUOTA,
          edit=EditRule(locked_reason="다음 날 예보가 나온 뒤에 받아야 한다")),
    _spec("mobility_airport_bus_collection", "공항버스 노선", "timetable", "공항마다 버스 노선, 타는 곳, 요금, 첫차와 막차",
          MOBILITY_CRONS["airport-bus"], "노선은 드물게 바뀌고 한 번에 스무 번 안팎으로 부른다.", api="15158690",
          source="한국공항공사", quota=Quota(daily_limit=5000), edit=_MONTHLY_LOCK),
    _spec("mobility_park_parking_collection", "국립공원 주차장", "place", "국립공원 주차장의 주소와 주차면 수",
          MOBILITY_CRONS["park-parking"], "두 번만 부르고 1분 안에 끝난다.", api="15179670", source="국립공원공단",
          source_update="수시", quota=Quota(daily_limit=10000), edit=_MONTHLY_LOCK),
    _spec("mobility_ferry_stops_collection", "여객선 기항 순서", "reference", "항로마다 들르는 항구의 순서와 방향별 정차 여부",
          MOBILITY_CRONS["ferry-stops"], "1분 안에 끝난다.", api="15157337", source="한국해양교통안전공단", quota=_KOMSA_QUOTA,
          edit=_MONTHLY_LOCK),
    _spec("mobility_ferry_monthly_collection", "여객선 월별 운항", "reference", "출발 항구와 항로의 계획과 운항 편수, 기상특보 취소 건수",
          MOBILITY_CRONS["ferry-monthly"], "원천이 몇 달씩 늦어 자료가 있는 달을 거꾸로 찾는다. 항로 통계는 15142313이다.", api="15142310",
          source="한국해양교통안전공단", quota=_KOMSA_QUOTA, edit=_MONTHLY_LOCK),
    _spec("mobility_small_ferry_collection", "유도선 항로", "reference", "여객선 시간표에 없는 짧은 뱃길의 출발과 도착",
          MOBILITY_CRONS["small-ferry"], "원천이 한 해에 한 번 바뀐다.", api="15068276", source="해양경찰청", **_PUBLIC_FILE),
    _spec("mobility_ferry_license_collection", "여객선 면허", "reference", "배에 실을 수 있는 차량 대수와 정원",
          MOBILITY_CRONS["ferry-license"], "원천이 한 해에 한 번 바뀐다.", api="15134063", source="한국해양교통안전공단", **_PUBLIC_FILE),
    _spec("mobility_ferry_facility_collection", "여객선 기항지 시설", "place", "기항지의 대합실과 매표소(2024년 자료)",
          MOBILITY_CRONS["ferry-facility"], "원천이 2024년 뒤로 바뀌지 않았다.", api="15103143", source="한국해양수산개발원", **_PUBLIC_FILE),
    _spec("mobility_ferry_booking_collection", "울릉도·독도 여객선 예약처", "reference", "선사의 전화와 예약 사이트",
          MOBILITY_CRONS["ferry-booking"], "원천이 한 해에 한 번 바뀐다.", api="15052157", source="경상북도", **_PUBLIC_FILE),
    _spec("mobility_parking_spaces_collection", "주차장의 남은 자리", "realtime", "주차장마다 지금 남은 주차면 수",
          MOBILITY_CRONS["parking-spaces"], "원천이 느려 한 번에 십 분쯤 걸린다. 유가를 받는 동안은 기다렸다가 한 번만 받는다.", api="15099883", source="한국교통안전공단",
          quota=Quota(daily_limit=10000, daily_share=SPACES_DAILY_CALLS), edit=EditRule(locked_reason="받는 데 걸리는 시간과 오래됨 기준에 맞춘 간격이다")),
    _spec("highway_retention", "고속도로 자료 정리", INTERNAL, "보존 기간이 지난 고속도로 소통과 돌발을 지운다",
          HIGHWAY_RETENTION_SCHEDULE_CRON, "실시간 수집과 겹치지 않는 새벽이다.", edit=EditRule(locked_reason="운영 작업")),
    _spec("parking_statistics_archive", "주차 통계 보관", INTERNAL, "지난 공항 주차 자료를 통계로 옮긴다",
          PARKING_ARCHIVE_SCHEDULE_CRON, "고속도로 자료 정리가 끝난 뒤에 돈다.", edit=EditRule(locked_reason="운영 작업")),
    _spec("rest_area_menu_recommendations", "휴게소 추천 메뉴", INTERNAL, "AI로 휴게소의 추천 메뉴를 고른다. 키가 있을 때만 돈다",
          "35 6 1 * *", "비용이 들어 한 달에 한 번만 돈다.", edit=EditRule(locked_reason="비용이 드는 작업")),
)

DEFAULT_CRONS = {spec.schedule: cron for cron, spec in _ENTRIES}

#: 아직 확인하지 못한 칸. 줄어들기만 한다.
_TO_CONFIRM = {
    "terms": ("fuel_collection", "kric_timetable_collection", "kric_route_collection", "rail_reference_collection",
              "rail_amenity_collection", "rest_area_reference_collection", "rest_area_food_collection",
              "rest_area_fuel_price_collection", "place_location_collection", "kakao_place_location_collection",
              "public_parking_reference", "mobility_shelters_collection"),
    "source_update": ("fuel_collection", "rail_amenity_collection", "rest_area_reference_collection",
                      "rest_area_food_collection", "rest_area_fuel_price_collection", "place_location_collection",
                      "kakao_place_location_collection"),
    "quota": ("realtime_collection", "kric_timetable_collection", "kric_route_collection", "rail_reference_collection",
              "general_rail_timetable_collection", "ferry_timetable_collection", "maritime_reference_collection",
              "bus_reference_collection", "rest_area_reference_collection", "rest_area_food_collection",
              "rest_area_fuel_price_collection", "place_location_collection", "kakao_place_location_collection",
              "mobility_parking_live_collection", "mobility_ev_collection"),
}

#: 일정 없이 감지기가 때가 된 곳을 골라 도는 수집. 이름은 화면 주소에 쓰므로 바꾸지 않는다.
ADDRESS_REFRESH = SensorCollection(
    name="address_refresh", sensor="transport_address_refresh", job="address_refresh_job",
    label="도로명과 지번 주소 갱신", kind="place",
    provides="좌표가 있는 주유소, 버스터미널, 항구, 철도역, 휴게소의 주소. 곳마다 6개월에 한 번 다시 확인한다",
    source="국토교통부 브이월드, 카카오", source_update=TO_CONFIRM, terms=TO_CONFIRM, quota=Quota(daily_limit=TO_CONFIRM),
    apply_url="https://www.vworld.kr/dev/v4apiRefer.do", docs_url="https://www.vworld.kr/dev/v4apiRefer.do",
)

EV_STATUS = LoopCollection(
    name="ev_status", interval=EV_STATUS_INTERVAL, label="전기차 충전기 상태", kind="realtime",
    provides="충전기마다 충전 대기, 충전 중 같은 지금 상태. 하루 호출 수에 따라 5~8분마다 받는다",
    source="한국환경공단", source_update="실시간(포털 표시)", terms="공공저작물 출처표시(제1유형)", quota=Quota(daily_limit=1000),
    apply_url=_portal("15076352"), docs_url=_portal("15076352"),
)

#: 한도와 오늘 부른 수는 네 API를 더한 값이다. 앱은 API마다 따로 세어 멈춘다(`airport_departure.PARTS`).
AIRPORT_DEPARTURE = LoopCollection(
    name="airport_departure", interval=AIRPORT_DEPARTURE_INTERVAL, label="공항 출발 혼잡과 대기", kind="realtime",
    provides="다섯 공항의 국내선 혼잡도와 구간별 소요시간, 인천공항 출국장 대기. 공항이 쉬는 시간에는 부르지 않는다",
    source="한국공항공사, 인천국제공항공사", source_update=_REALTIME, terms=_FREE,
    quota=Quota(daily_limit=sum(part.daily_limit for part in AIRPORT_DEPARTURE_PARTS)),
    apply_url=_portal("15148225"), docs_url=_portal("15148225"),
)

CATALOG = CollectionCatalog(
    specs=tuple(spec for _, spec in _ENTRIES), schedules=DEFAULT_CRONS,
    to_confirm=frozenset((f"{name}_job_schedule", field) for field, names in _TO_CONFIRM.items() for name in names)
    | {(ADDRESS_REFRESH.name, field) for field in _TO_CONFIRM},
    sensors=(ADDRESS_REFRESH,), sensor_names=frozenset({ADDRESS_REFRESH.sensor}), jobs=frozenset({ADDRESS_REFRESH.job}),
    loops=(EV_STATUS, AIRPORT_DEPARTURE),
)
