# 철도역 상세 service export — 도시철도 역 하루 시간표·다음 열차

2026-12-02 추가. 지하철(도시철도) 역 상세 시트(행선지별 다음 열차, 전체 예정 시간표, 첫차·막차)를 철도역 export 키 하나로 채우는
service export다. [주유소 상세 계약](service-fuel-station-detail.md)·[공항 상세 계약](service-airport-detail.md)과 같은 소비자·인증·
오류 봉투·ETag 관례를 따른다. 새 표·migration·원천 조회는 없다 — 공개 `/v1/transport/rail/timetables`와 같은 저장 시간표 조회
(`stored_rail_timetables`)와 다음 열차 규칙(`upcoming_clock`)을 그대로 쓴다. **예정 시간표이며 실시간 도착 정보가 아니다.**

## 소비자·인증·키

- **PinVi 서버**(첫 소비자, 2026-12-02 소유자 결정 — Map ADR-135 / PinVi ADR-086)가 서버 대 서버로 직접 부른다. 인증·allowlist·
  인증 404(`ROUTE_NOT_FOUND`)·ETag/304·gzip·`Cache-Control: private, no-cache`는 [공항 상세 계약](service-airport-detail.md#소비자와-인증)과 같다.
- 키는 Map이 준 transport 철도역 키 **`identity_key`**다(= `/v1/service/exports/rail-stations` item의 `natural_key` 값,
  `rail_station_references.identity_key`). 응답도 같은 이름 `identity_key`로 되돌려 준다.
  - 도시철도(KRIC 공개 파일 `kric_public_file`): `운영기관|노선|역번호|역명`, 예: `서울교통공사|2호선|222|강남`.
  - 일반철도·KTX(`kric_general_portal`): `kric_general_portal:<역 id>`.
- 키는 경로 한 마디로 **URL 인코딩**해서 넣는다(`encodeURIComponent`). `|`는 인코딩하지 않아도 되고 한글·공백·`/`는 인코딩한다.
- **`kric_general_portal:`로 시작하는 키(일반철도·KTX)는 부르지 않는다** — 접두어만으로 시간표가 없다고 정해진다(아래 "일반철도").
  불러도 404 `RAIL_STATION_TIMETABLE_UNSUPPORTED`이고 gateway 상세 몫만 쓴다.
- 키는 철도역 export가 **지금 내는 집합**(승인 head의 membership)에 있어야 한다. 저장돼 있어도 membership에서 빠진 역은
  404 `RAIL_STATION_NOT_FOUND`다(소비자는 그 역을 Map에서 사라진 것처럼 다룬다).

## 시간표

`GET /v1/service/exports/rail-stations/{identity_key}/timetable?date=&direction=`

- `date`(선택): KST 운행 날짜 `YYYY-MM-DD`. 생략하면 오늘. 오늘부터 31일 뒤까지(공휴일 달력이 저장된 범위), 그 밖 422.
  - 오늘: 공개 시간표와 같은 판정 — 공휴일 달력(`rail_service_days`, 확인 48시간 이내)으로 운행 요일을 정하고(`basis=calendar`)
    다음 열차를 계산한다. 0~4시는 전일 운행 연장 여부를 확정하지 않아 `basis=overnight_unresolved`(시간표 없음), 달력이 없거나
    오래됐으면 `calendar_unavailable`(시간표 없음).
  - 오늘이 아닌 날짜: 달력의 그 날짜 운행 요일 시간표(`basis=selected_period`), 다음 열차 없음. 달력에 없으면 `calendar_unavailable`,
    `status=day_unresolved`, `groups=[]` — 다른 요일 시간표를 추정해 내지 않는다.
- `direction`(선택): 행선지(종착역) 이름 하나로 `groups`를 거른다. 값은 응답 `groups[].destination_name`을 그대로 쓴다(모르는 값은 빈 `groups`).
- 본문: `station_name`·`line_name`, `service_date`, `day_code`(7 토요일·8 평일·9 휴일, 못 정하면 null), `basis`, `status`
  (`stored`·`not_collected`·`unlinked`·`day_unresolved`), `collection_status`(최근 수집 결과 `stored`·`no_data`·`error`·`pending`),
  `last_attempt_at`, `collected_at`, `stale`(저장본 8일 초과), `source_name`(KRIC·부산교통공사), `time_precision`,
  `next_departures_available`, `groups[]`.
- `groups[]`: 관리 화면 역 상세의 행선지 카드와 같은 묶음(행선지 이름별, 첫 시각 순). 각 묶음은 `destination_name`(없으면 null),
  `arrival_only`(도착 시각만 있는 종착 열차), `first_time`·`last_time`(첫차·막차, 원문 표기 `HHMMSS` 또는 `HH:MM`),
  `next_departures`(지금 이후 최대 3개), `departures`(전체 예정, 시각 순). 행은 공개 시간표의 `RailDepartureItem`
  (`train_number`·`departure_time`·`arrival_time`·`origin_name`·`destination_name`)과 같다.
- `next_departures_available=true`는 `basis=calendar`, `status=stored`, 저장본 8일 이내이고 `collection_status`가 `no_data`가 아닐 때만이다.
  시간표는 7일마다 새로 받으므로 한 번 실패해도(`error`) 기한 안의 저장본으로 계산한다. 다음 열차 규칙은 공개 시간표와 같다 — 날짜 없는 계획 시각은 같은 날 05~23시 범위만 다음 열차로 본다.
  false면 `next_departures`는 모두 빈 목록이고 전체 시간표만 참고한다.
- 시간표가 없는 경우도 **200**이다: `status=not_collected`(아직 수집 전), `unlinked`(공식 역 코드와 연결 안 됨), `day_unresolved`.
  `collection_status=no_data`는 "제공기관이 시간표를 주지 않음"이지 운행 없음이 아니다.
- `meta`: `source_collected_at` = 시간표 저장 시각(없으면 null), `source_status` = 저장본이 8일을 넘었으면 `stale`, 그 밖은 `ok`
  — 시간표가 없는 상태(`not_collected`·`unlinked`·`day_unresolved`)는 원천 실패가 아니라 `status`가 이유를 말한다. `item_count` = `groups`
  안 `departures` 합.

| 상태 | 뜻 |
| --- | --- |
| 200 | 위 본문(시간표 없음 포함) |
| 404 `RAIL_STATION_NOT_FOUND` | 모르는 키, 또는 철도역 export membership에 없는 역 |
| 404 `RAIL_STATION_TIMETABLE_UNSUPPORTED` | 일반철도·KTX 키 — 아래 "일반철도" |
| 422 | `date` 형식·범위, `direction` 길이 |
| 503 `EXPORT_QUERY_TIMEOUT` | 문장 상한 5초 초과(Retry-After 5, `meta` 없음) |
| 503 `TRANSIENT_DB` | 일시 DB 불가·handler 상한 25초 초과 |
| 503 `EXPORT_BUSY` | gateway 상세 몫 동시 상한(8, 공항·주유소 상세와 공유) 초과. Retry-After 10 — 짧게 유한 재시도 |

- **권장 read timeout 10초**(역 1곳 유니크 인덱스 조회 + 저장 시간표 1행, 평소 수십 ms). ETag는 다음 열차가 지나가면 바뀐다.

```json
{"meta":{"generated_at":"2026-12-02T03:00:01Z","source_collected_at":"2026-12-02T02:00:00Z","source_status":"ok","item_count":6},
 "identity_key":"서울교통공사|2호선|222|강남","station_name":"강남","line_name":"2호선","service_date":"2026-12-02",
 "day_code":"8","basis":"calendar","status":"stored","collection_status":"stored","last_attempt_at":"2026-12-02T02:00:00Z",
 "collected_at":"2026-12-02T02:00:00Z","stale":false,"source_name":"KRIC","time_precision":null,"next_departures_available":true,
 "groups":[{"destination_name":"시청","arrival_only":false,"first_time":"053000","last_time":"235800",
   "next_departures":[{"train_number":"2112","departure_time":"121000","arrival_time":null,"origin_name":"성수","destination_name":"시청"},"…"],
   "departures":["…"]},"…"]}
```

## 역 상세

`GET /v1/service/exports/rail-stations/{identity_key}/detail`

2026-12-22 추가. 노선의 역 순서·앞뒤 역, KRIC 역 파일의 시설 표시, 편의시설 목록(2026-12-23)을 준다. 키·인증·ETag·503 규칙은 시간표와 같고 저장된 자료만 읽는다.
일반철도·KTX 키는 404 `RAIL_STATION_DETAIL_UNSUPPORTED`다.

- `routes.status`: `stored`, `not_collected`(아직 받지 못함), `no_data`(원천에 이 노선 자료가 없음), `not_listed`(노선 자료에 이 역이 없음),
  `unlinked`(공식 역 코드와 연결 안 됨). `stored`가 아니면 `routes.routes`는 빈 목록이다. 최근 시도 결과는 `collection_status`에 따로 준다.
- `routes.routes[]`: `route_code`·`route_name`, 이 역의 `station_sequence`, `has_branches`, `previous`·`next`, 노선 전체 `stops[]`(순번 순).
  `stops[].identity_key`는 철도역 export에 있는 역만 채운다. 없으면 이름만 보이고 이동 링크를 만들지 않는다.
- `previous`·`next`는 원천 순번이 하나 작은 역과 큰 역이다. 상행·하행이나 "이번 열차가 가는 쪽"을 뜻하지 않는다. `status=known`일 때만 `stop`이 있다.
  - `known`: 옆 순번의 역 가운데 실제 이웃이 하나이고, 아래 근거로 확인했다. 지선이 섞인 순번이어도 이웃일 수 있는 역이 하나면 `known`이다.
  - `list_end`: 원천 목록의 끝이다. 종점일 수도, 순환선의 이음매일 수도 있어(2호선 시청·을지로입구) "종점"이라고 쓰지 않는다.
    사람이 확인한 지선이 끝나는 역(2호선 신설동·까치산)도 끝 쪽은 `list_end`다.
  - `branched`: 지선 때문에 하나로 정할 수 없다. 확인된 이웃을 `stops[]`에 모두 준다(순서 없음). 둘 이상이면 노선이 실제로 갈라진다(1호선 구로·
    금천구청·병점, 5호선 강동, 경춘선 상봉). 2호선 신도림·성수도 그렇다. 하나이거나 비어 있으면 확인하지 못한 역이 더 있을 수 있다.
    다른 상태의 `stops`는 빈 목록이다.
  - `sequence_gap`: 옆 순번이 원천에 없다(5호선 48번).
  - `unverified`: 순번은 이어지지만 실제 이웃인지 확인되지 않았다. 이웃이 아닐 수 있다(6호선 구산과 새절 사이에는 응암이 있고, GTX-A
    동탄과 서울역은 끊긴 두 구간의 끝이다).
- **이웃의 근거**: 순번만으로는 지선·끊긴 구간·두 번 실린 경계역에서 틀린 역이 나온다. 그래서 저장된 시간표에서 같은 열차(요일·열차번호·시발역·
  종착역이 같은 운행)가 두 역에 연달아 설 때만 인정한다. 두 역에 모두 서면서 연달아 서지 않는 열차가 연달아 서는 열차의 1%를 넘으면 인정하지
  않는다(급행만 연달아 서는 역을 거른다. 1%는 원천의 시각 오류 몫으로, 5호선은 약 720편 가운데 1~2편이다). 이름이 같은 두 역도 이웃이 아니다.
  - 연달아 서는 열차는 두 역 중 열차가 적은 쪽의 절반 이상이어야 한다. 끊긴 두 구간에서 열차번호 몇 개가 우연히 겹친 것을 거른다. 급행이 지나치는
    역은 열차가 적은 쪽이라 영향이 없다(2026-12-22 확인된 구간의 최솟값은 99.4%).
  - **시간표가 저장되지 않은 역**은 열차가 그냥 지나친 것처럼 보인다. 그 역과 순번의 앞뒤 역이 낀 구간은 `unverified`이고, 그 역이 노선 목록에 없어 어디
    있는지 모르면 노선 전체가 `unverified`다. 지금은 2호선 신정지선·성수지선의 8개 역과 경의중앙선 도라산이 그렇다.
  - 구산과 새절은 고정 거부 목록(`NOT_ADJACENT`)에도 있다. 응암은 목록의 1번이라, 응암의 시간표가 빠지면 순번으로는 둘 사이의 역임을 알 수 없다.
  - 부산 1~4호선은 저장된 시간표에 열차번호가 없고 신분당선은 시간표가 없다. 이 다섯 노선은 순서를 직접 확인한 역 목록(2026-12-22)과 순번·코드·이름이
    모두 같을 때만 인정하고, 위의 시간표 조건은 보지 않는다. 하나라도 달라지면 노선 전체가 `unverified`가 된다. 다시 확인한 뒤 `kric_route_neighbors.REVIEWED_ROUTES`의 지문을 바꾼다.
  - 갈림 구간에서 "이웃이 아니다"는 두 역이 모두 그쪽의 다른 역과 이웃으로 확인됐을 때만 적는다. 그쪽에 이웃이 하나도 없는 역은 갈래의 끝일 수도, 시간표가 개정 전 것이어서
    어긋난 것일 수도 있어 미확인으로 둔다. 그래서 갈래의 끝과 나란한 역의 반대쪽(관악의 앞, 하남풍산의 앞 등 9곳, 2026-12-23)은 확인된 역이 하나여도 `branched`다.
  - 갈림 구간의 판정은 정차역의 `next_links`로 저장한다. 노선이나 그 노선의 시간표를 새로 받을 때마다 채운다.
  - **2호선의 두 지선**은 시간표가 없어 공식 순서를 고정 목록(`REVIEWED_BRANCHES`)으로 둔다: 성수-용답-신답-용두-신설동, 신도림-도림천-양천구청-신정네거리-까치산.
    2026-12-23에 [서울교통공사 사이버 노선도](http://www.seoulmetro.co.kr/kr/cyberStation.do), [서울교통공사 역간거리 파일](https://data.seoul.go.kr/dataList/OA-12034/F/1/datasetView.do)(2024-08-10),
    [서울시 지하철 노선도](https://mediahub.seoul.go.kr/archives/2009879)(2023-12)에서 순서가 같음을 확인했다. 지선 역에 시간표가 생기면 그 시간표가 목록과 같은 말을 할 때만 인정한다.
  - **고정 목록은 확인한 날의 역 목록(순번·코드·이름)에 묶여 있다.** 하나라도 달라지면 그 노선에는 쓰지 않아 해당 쪽이 비고, 수집 실행 기록의
    `outdated_review_routes`와 경고 로그에 노선이 나온다. 노선도를 다시 확인한 뒤 `REVIEWED_ROUTES`나 `REVIEWED_BRANCHES`의 지문을 바꾼다.
- **두 자료의 역을 잇는 방법**: 노선 자료와 역 코드 파일은 역 코드로 잇는다. 코드가 다르면(신분당선 12곳, 부산 1호선 다대포 쪽 5곳) 같은 운영기관·노선에서
  코드로 이어지지 않은 역끼리 이름을 비교하고, 양쪽에 하나씩일 때만 잇는다.
- **역 번호·좌표로 이웃을 채우지 않는다.** 소비자도 `known`이 아닌 쪽을 비워 둔다. 순서 목록(`stops[]`)은 판정과 관계없이 준다.
- `facilities[]`는 `transfer`·`lost_and_found`·`safety_step`·`screen_door`·`platform_connection` 다섯 항목이 항상 있다.
  `available`은 `true`(있음), `false`(원천이 없다고 적음), `null`(빈칸이거나 뜻이 확인되지 않은 표기)이다. **`null`을 "없음"으로 보이지 않는다.**
  `source_value`는 원문이다. 서울교통공사 환승역은 `가능` 대신 `O`로 적혀 있다. 이 회사의 환승역이 아닌 역은 빈칸이라 `null`이다.
- `amenities[]`는 KRIC 편의시설 공개 파일의 16개 항목이 항상 있다: `elevator` 엘리베이터, `escalator` 에스컬레이터, `wheelchair_lift` 휠체어리프트,
  `moving_walk` 무빙워크, `toilet` 화장실, `nursing_room` 수유실, `wheelchair_charger` 전동휠체어 충전, `phone_charger` 휴대전화 충전,
  `customer_center` 고객센터, `mobility_helper` 교통약자 도우미, `lost_and_found` 유실물센터, `locker` 물품보관함, `civil_kiosk` 무인민원발급기,
  `atm` ATM, `bicycle_rack` 자전거 보관소, `transfer_parking` 환승주차장. 무엇을 화면에 보일지는 소비자가 정한다.
  - `status`: `listed`(이 역의 자료가 있음), `no_data`(파일에서 이 역을 찾지 못함), `not_collected`(파일을 아직 받지 못함).
    **`no_data`를 "시설 없음"으로 보이지 않는다.** 파일에는 시설이 있는 역만 적힌 것으로 보이고, 이름이 달라 잇지 못한 역도 여기에 든다.
  - `items[]`는 파일의 한 행이고 값은 원문 문자열이다(층, 상세 위치, 가까운 출입구, 운영 시간, 대수 등). 없는 값은 `null`이다.
    `phone_number`는 기관 번호만 `02-123-4567` 꼴로 싣고 여러 개면 쉼표로 잇는다. 휴대전화와 참고사항은 싣지 않는다. 없어졌다고 적힌 시설은 뺐다.
    `operation_status`는 파일 기준일의 상태이고 지금 상태가 아니다.
  - 기준일은 시설마다, 역마다 다르다(2020~2026년). `reference_date`는 이 역 자료 가운데 가장 이른 기준일이고 각 행에도 있다. 날짜로 읽히지 않으면
    `null`이다. **화면에는 기준일을 함께 보인다.** `collected_at`은 이 서비스가 파일을 게시한 시각이다.
- `meta.source_collected_at`은 노선 순서 저장 시각이다. 노선 순서는 3개월에 한 번 받고, 100일을 넘으면 `source_status=stale`이다. 시설의 저장 시각은 `facilities_collected_at`이다.

```json
{"identity_key":"서울교통공사|2호선|222|강남","station_name":"강남","line_name":"2호선",
 "routes":{"status":"stored","collection_status":"stored","stale":false,"source_name":"KRIC","routes":[
  {"route_code":"2","route_name":"2호선","station_sequence":23,"has_branches":true,
   "previous":{"status":"known","stop":{"sequence":22,"operator_code":"S1","station_code":"223","station_name":"교대(법원.검찰청)","identity_key":"…"},"stops":[]},
   "next":{"status":"known","stop":{"sequence":24,"operator_code":"S1","station_code":"221","station_name":"역삼","identity_key":"…"},"stops":[]},"stops":["…"]}]},
 "facilities":[{"code":"transfer","name":"환승 가능","available":true,"source_value":"O"},"…"],
 "amenities":[{"code":"toilet","name":"화장실","status":"listed","reference_date":"2025-12-31","collected_at":"2027-01-01T19:21:00Z",
   "items":[{"location":"지하1층 대합실","ground":"지하","floor":"1","gate":"내부","exit_number":"1","reference_date":"2025-12-31","…":null}]},
  {"code":"moving_walk","name":"무빙워크","status":"no_data","items":[],"reference_date":null,"collected_at":"2027-01-01T19:20:00Z"},"…"]}
```

## 철도역과 공식 역 코드의 연결

시간표와 노선 순서는 공식 역 코드로 저장한다. 철도역 export의 역은 이름과 번호로 공식 역 코드에 잇는다(`rail_station_mapping.automatic_station_mappings`).
앞 규칙이 이은 역은 뒤 규칙이 바꾸지 않고, 어느 규칙이든 양쪽에 후보가 하나일 때만 잇는다.

1. `exact_identity`: 운영기관·노선·역 이름이 모두 같다.
2. `station_number_and_name`: 역 번호가 같고, 괄호와 끝의 "역"을 뗀 이름이 같다.
3. `line_and_name`(2026-12-23 추가): 운영기관·노선이 같고, 괄호·끝의 "역"·문장 부호를 뗀 이름이 같다. 두 파일이 운영기관이나 노선 이름을 다르게 적는 곳은
   `OFFICIAL_LINES`에, 이름이 바뀐 역 세 곳은 `RENAMED_STATIONS`에 적는다. 좌표나 비슷한 이름으로는 잇지 않는다.

이어지지 않은 역은 시간표와 앞뒤 역이 모두 `unlinked`다. 새 규칙은 다음 역 코드 동기화 때 적용된다. 관리 화면의 자동 연결 미리보기로 먼저 확인하고 적용할 수도 있다.

## 일반철도·KTX는 역 하나의 시간표가 없다

확인한 원천(2026-12-02): transport의 일반철도 조회는 TAGO 열차정보(`/v1/transport/rail/general/timetable`,
`general_rail_routes.py`)뿐이고 이것은 **출발역·도착역 쌍과 날짜**로만 조회된다(`timetable_list(departure_station_id, arrival_station_id,
departure_date)`). 역 하나의 출발 안내판 API가 없고, 이 경로는 요청 때 제공기관을 부르며 일일 96회 상한으로 보호된다. 키의 역 id
(`kric_general_portal:` 뒤, KRIC 일반철도 역 목록의 id)가 TAGO 역 id(`NAT…`)와 같은 체계라는 연결도 저장돼 있지 않다. KRIC 일반철도 역 목록
(`KricGeneralStationClient`)과 코레일 공개 역 안내(`KorailPublicClient`)는 역 기준정보뿐이다. 그래서 싼 역별 출발 원천이 없어
일반철도 키는 404 `RAIL_STATION_TIMETABLE_UNSUPPORTED`다(키 자체를 모르면 `RAIL_STATION_NOT_FOUND`). 소비자는 접두어로 미리 가려
부르지 않고 시간표 영역을 숨긴다.

검증: `backend/tests/test_service_rail_timetable.py`(행선지 묶음·다음 열차 3개·도착 전용 묶음·공개 시간표와 같은 행·`|` 원문/인코딩 키·
direction 필터·미래 날짜 달력/달력 없음·날짜 범위 422·수집 전 200(`source_status=ok`)·stale·404 code 둘·membership 밖 404·ETag/gzip·인증).
역 상세는 `backend/tests/test_service_rail_station_detail.py`, 노선 순서 수집은 `backend/tests/test_kric_route_collection.py`, 이웃 확인은 `backend/tests/test_kric_route_neighbors.py`, 편의시설 파일 수집과 역 연결은 `backend/tests/test_rail_amenity_collection.py`.
