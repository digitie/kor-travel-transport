# 내부 service export — 생산자 운영 계약

`/v1/service/exports/*`(kor-travel-map용 내부 export)의 생산자 쪽 세부다. 왜 이런 구조인지는
[ADR-013](../adr/013-internal-service-exports-for-map.md)이, 기계 계약은 `docs/openapi.json`(CI `scripts/export_openapi.py --check`)이
정본이다. 다른 문서가 이미 정본인 것은 여기서 되풀이하지 않고 링크한다.

| 주제 | 정본 |
|---|---|
| 503 사유 `code` 사전·`Retry-After` 힌트 표·소비자 처리("나이 기준 혼합")·로그 줄 | [Map 인계 "503 사유 code와 Retry-After"](../map-service-exports-handoff.md#503-사유-code와-retry-after-2026-11-24) |
| 휴게소 먹거리 item 필드 | [Map 인계 "휴게소 먹거리 T1"](../map-service-exports-handoff.md#휴게소-먹거리-t1-rest-area-food-2026-11-27) |
| T1 전송 구현(gzip·snapshot 상한·본문 구성 slot·rollback·측정) | [성능 기준 "Map T1 export 본문 구성과 연결 반납"](performance.md#map-t1-export-본문-구성과-연결-반납-2026-11-24) |
| T2/T3 고정 snapshot 계약 | [Map 인계](../map-service-exports-handoff.md), [T2/T3 설계](../design/map-current-reference-exports.md) |
| T4 가격 이력 | [가격 이력 계약](../map-service-price-history.md) |
| T4 주유소 요약·가격 등급·지역 비교·시군구 분포 | [주유소 상세 계약](../service-fuel-station-detail.md)(소비자: Map·PinVi 직접) |
| 공항 상세: 하루 출도착(`/airports/{iata}/flights`)·주차 현황·평소 대비·요일×시(`/airports/{iata}/parking`) | [공항 상세 계약](../service-airport-detail.md)(소비자: PinVi 직접) |
| 도시철도 역의 노선 순서·앞뒤 역·시설 표시(`/rail-stations/{identity_key}/detail`) | [철도역 상세 계약](../service-rail-station-detail.md#역-상세) |
| 도시철도 역 하루 시간표·다음 열차(`/rail-stations/{identity_key}/timetable`), 일반철도 키 404 | [철도역 상세 계약](../service-rail-station-detail.md)(소비자: PinVi 직접) |
| gateway 동시 상한 몫: Map 일괄·가격 이력(`transport_export` 6)과 상세 시트 경로(`transport_export_detail` 8) | `deploy/transport-admin/api-gateway.conf.template`, [공항 상세 계약](../service-airport-detail.md#소비자와-인증) |
| 503 상태 코드 변경의 배포 보류(해제됨) | [배포 런북](../runbooks/deployment.md#배포-보류해제됨-export-503-상태-코드-변경2026-11-24-pr-277) |

## 1. 표면과 인증 (ADR-013 결정 1·2)

- T1 경로: `GET /v1/service/exports/{fuel-stations,rest-areas,rest-area-fuel-prices,highway-incidents/active,airports,rest-area-food}`.
  모양은 kor-travel-concierge export와 같은 무-envelope `{items, next_cursor, has_more}` + `collection`(근거 수집의 마지막
  성공·실패·stale) + `generated_at`. cursor는 불투명 문자열이고 각 item은 안정 자연키와 원본 provider 행(`raw`)을 담는다.
- 인증: 헤더 `X-Kor-Travel-Transport-Service-Token`(설정 `TRANSPORT_SERVICE_EXPORT_TOKEN`, 공용 `service_tokens`가 확인)
  **그리고** 접속한 peer 주소(`request.client.host`)가 `SERVICE_EXPORT_ALLOWED_CLIENTS_CSV`(CIDR, 기본 `127.0.0.1/32,::1/128`)
  안이어야 한다. 하나라도 어긋나면 404다. 토큰이 비면 export 전체가 404다. 같은 헤더가 둘이어도 404다.
  32자 미만이거나 예시 값, 다른 용도의 키와 같은 값이면 API가 뜨지 않는다. 값을 보이지 않고 확인하는 명령은
  `python -m kortravelcommon.service_tokens TRANSPORT_SERVICE_EXPORT_TOKEN FUEL_REFRESH_INTERNAL_TOKEN TRANSPORT_ADMIN_WRITE_TOKEN`이다.
  관리 화면의 `TRANSPORT_ADMIN_WRITE_TOKEN`도 같은 규칙으로 본다.
- 토큰 교체: `TRANSPORT_SERVICE_EXPORT_TOKEN_NEXT`에 새 값을 넣으면 두 값을 모두 받는다. 부르는 앱(Map, PinVi)을 새 값으로 바꾼 뒤
  지표 `transport_service_token_last_used_timestamp_seconds{key="exports",slot="current"}`가 멈춘 것을 보고 지금 값을 새 값으로 바꾼다.
  cursor는 다음 값이 있으면 그 값으로 서명하고 두 값으로 확인하므로 바꾸는 동안에도 이어 읽는다. 순서의 정본은 common의
  `docs/runbooks/api-callers.md`다.
- **Odroid 운영의 실제 경계(2026-10-19, 7e4e652a)**: Map(n150)은 backend에 직접 붙지 않고 API gateway(12301)의
  `location ^~ /v1/service/exports/`(`deploy/transport-admin/api-gateway.conf.template`)를 거친다. 이 location은
  `TRANSPORT_EXPORT_CONSUMER_CIDR`로 만든 allowlist(`deploy/transport-admin/19-export-allowlist.sh`, 빈 값이면 모두 거부)와 GET만
  허용하고, `127.0.0.1:12302`로 넘기며 `Host`를 `127.0.0.1`로, `X-Forwarded-For`를 빈 값으로 덮어 XFF로 peer 판정을 우회하지 못하게
  한다. 토큰 헤더는 그대로 전달된다. 그래서 backend가 보는 peer는 loopback이고(`SERVICE_EXPORT_ALLOWED_CLIENTS_CSV`는 기본 loopback
  그대로), **실제 네트워크 경계는 gateway CIDR allowlist + 토큰**이다. CIDR 거부는 403, 토큰 불일치는 404다(감사 T1-13,
  [2026-11-24 보고서](../reports/2026-11-24-map-call-performance-reliability.md)). 동시 요청 상한 거절 503은 [Map 인계](../map-service-exports-handoff.md#503-사유-code와-retry-after-2026-11-24)의 `EXPORT_BUSY` 행이다.
- `Host` 헤더는 호출자가 정하는 값이라 쓰지 않는다(2026-10-02 리뷰 T1: `curl -H 'Host: 127.0.0.1' http://192.168.1.14:14001/...`가
  통과했다). backend는 host network라 peer 주소가 실제 접속 주소다.
- 공개 웹 프록시(`frontend/src/app/api/backend/[...path]`)는 이 경로를 allowlist에 두지 않는다. API gateway는 위 export location
  외의 경로로는 export를 넘기지 않는다.
- standalone 개발에서 Map이 docker bridge(`host.docker.internal`)로 부르면 그 bridge 대역을 `SERVICE_EXPORT_ALLOWED_CLIENTS_CSV`에
  명시해 연다. 호스트 이전 때의 allow-list 결정은 [ADR-014](../adr/014-odroid-host-and-deploy-host-flag.md) 결정 4다.
- 공항(결정 5): 주차 수집 여부와 무관하게 `python-krairport-api` 번들의 운영 공항 전체(포항경주 KPO 포함)를 ICAO·소재지·좌표와
  함께 내고, 주차 데이터 보유 여부는 `has_parking_data`로 표시한다.

## 2. 현재 집합과 신선도 (ADR-013 결정 3)

| dataset | 200을 막는 조건(503) | stale 기준 | 현재 집합 |
|---|---|---|---|
| `fuel-stations` | 이력 없음, 마지막 **성공**이 기준 초과 | 27.5시간(2026-11-24 전 24시간, 4절) | 마지막 성공보다 3일 이전까지 재관측된 행 |
| `rest-areas` | 같음 | 3일 | 같음 |
| `rest-area-fuel-prices` | 같음 | 12시간 | 같음 |
| `rest-area-food` | 같음 | 3일(`REFERENCE_STALE_AFTER`) | 마지막 성공 수집이 본 행 그대로(6절) |
| `highway-incidents/active` | 이력 없음, 마지막 **시도** 실패, 30분 초과 | 30분 | 마지막 성공 수집이 본 사건 전체, 페이지 없음 |

- 근거 수집이 꺼진 dataset(`REST_AREA_COLLECTION_ENABLED=false`)도 이력이 없으니 503이다 — 빈 200을 주면 소비자가 전량 삭제로 읽는다.
- 200 본문의 `collection.failed`·`stale`은 "이 집합을 낼 수 없다"는 503 사유라 200이면 언제나 `false`다. 마지막 시도의 실패
  사실은 가산 필드 `collection.last_attempt_failed`로만 알리고 오류 문구는 내지 않는다.
- 상태 행과 데이터 행은 한 요청 안에서 REPEATABLE READ 한 snapshot으로 읽는다.
- 참조 데이터의 3일 재관측 여유는 일부 지역 실패 한 번으로 행이 사라지지 않게 하기 위함이다.
- 페이지는 요청마다 따로 판정한다. 페이지 도중 stale 기준을 넘거나 돌발 수집이 실패하면 다음 페이지가 503이고, 소비자는
  그 run 전체를 실패로 다룬다(참조 데이터에서 실패한 시도는 집합을 바꾸지 않으므로 페이지 판정에 영향이 없다).
- 돌발 수집은 상태의 `last_success_at`을 재관측 행의 `collected_at`과 같은 값으로 남겨, export가 "마지막 성공 수집의 활성
  집합"을 정확히 고르게 한다.

## 3. 참조 데이터는 마지막 성공의 나이로 판정한다 (2026-10-23 개정)

- **문제**: 옛 결정 3은 "마지막 수집이 실패했으면 503"이었다. 유가 수집이 실패하면 `next_due_at`이 약 8시간 뒤로 밀리고,
  그동안 `last_error`가 남아 `fuel-stations`가 계속 503이었다. odroid에서 브라우저 수집이 시간 상한(당시 7,200초) 근처에서
  연달아 실패하자 Map 적재가 약 32시간 끊겼다 — 그동안 저장된 집합은 마지막 성공 그대로 멀쩡했다.
- **결정**: 참조 데이터(주유소·휴게소·휴게소 유가)는 마지막 성공이 stale 기준 안이면 그 뒤 시도의 실패와 무관하게 마지막 성공
  수집의 집합을 200으로 낸다. 기준을 넘으면 예전처럼 503이다. `collection.failed`는 "실패 때문에 집합을 낼 수 없다"는 뜻으로
  좁혔고(참조 데이터에서는 언제나 false), 마지막 시도의 사실은 `collection.last_attempt_failed`로 낸다. 돌발은 바꾸지 않았다.
- **전제**: 실패한 시도는 마지막 성공의 집합을 바꾸지 않는다. 유가·휴게소 수집은 저장 실패·빈 집합·provider 오류 모두 저장
  transaction을 되돌리고 `last_success_at`을 옮기지 않는다(회귀 테스트
  `test_fuel_station_export_grace_follows_a_real_failed_collection`, `test_an_empty_rest_area_collection_fails_so_the_export_goes_503`).
- **소비자(Map)**: Map은 `last_success_at` 없음·`failed`·`stale`만 다시 확인하고(`require_current_collection`) 모르는 필드는
  읽지 않으므로 바뀌는 것이 없다 — 유예 구간의 200을 그대로 적재한다.
- **공개 지도 API와의 차이**: 공개 유가 API의 신선도(`fuel_read_model_freshness`)는 화면 표시용이라 여전히 마지막 시도 실패를
  stale로 표시한다. export는 "집합을 낼 수 있는가"를, 공개 API는 "사용자에게 오래됐을 수 있다고 알릴 것인가"를 판정하므로
  의도적으로 다르다. 공개 화면은 이 값이 참이어도 마지막 성공 뒤 24시간이 넘어야 지연을 알린다(2026-12-23, `lib/public-fuel-freshness.ts`).

## 4. 유가 수집 주기와 export 유예

수집 scheduler 쪽 동작(Dagster tick·in-process 대기·실행 소실 회수)의 정본은
[구조 문서](architecture.md)의 유가 주기 설명이고, 아래는 export 유예와 맞물리는 부분의 결정 이력이다.

- **주기(2026-10-23 소유자 결정)**: 성공한 유가 수집의 다음 예정은 수집 **완료** + 8시간이었고 schedule은 8시간 정각마다라,
  수집이 1~2시간 걸리는 동안 다음 tick을 늘 건너뛰어 실제 주기가 16시간이었다. 그러면 성공 뒤 첫 시도의 실패만으로 다음
  시도가 24시간 유예를 넘겼다. 그래서 다음 예정을 수집 **시작** + 8시간(tick마다 다른 시작 지연을 덮도록 15분 당김,
  `FUEL_NEXT_DUE_START_SLACK`)으로 바꿔 8시간 tick마다 돈다.
- **2026-11-24 정정**: 처음 기록은 "실패 경로(실패 시각 + 8시간)는 그대로다"였지만, 실패 경로도 claim 때 확정한 **시작** 기준
  예약을 보존한다(`_mark_fuel_failure`, `transport_collection.py`). 그래서 실패한 tick 뒤의 tick도 건너뛰지 않고 8시간마다 돈다
  (`test_regular_ticks_keep_one_failure_inside_the_export_grace`).
- **2026-12-25 시각 변경(소유자 결정)**: 아침 회차를 08:00에서 06:40으로 옮겼다. 간격은 6시간 40분, 9시간 20분, 8시간이고, 다음 예정은
  고정 간격이 아니라 다음 정기 시각이다(`next_fuel_due`). 어느 시각에서 시작해도 세 간격의 합은 24시간이라 아래 유예의 근거는 그대로다.
  신선도 경고는 이어진 두 간격 가운데 가장 긴 17시간 20분을 쓴다(`FUEL_FRESHNESS_CYCLES`).
- **남은 틈**: (1) 유예는 첫 성공의 **완료** 시각 + 24시간에 끝나므로, 세 번째 시도가 첫 성공보다 오래 걸리면 그 차이만큼(최대
  약 2시간) 503이 났다 — 2026-11-24 유예 연장으로 닫았다(아래). (2) 연속 실패 — 27.5시간 유예와 하루 3번의 정기 tick에서는
  **연속 두 번 실패까지 200**이고(세 번째 tick이 시작 + 24시간에 시작해 상한 3.5시간 안에 끝나면 유예 안), **세 번째 연속
  실패부터 503**이다.
- **하루 3회 상한**: 오피넷 호출은 하루 3회가 소유자 제한이고 Dagster에서는 정기 tick(KST 00:00, 06:40, 16:00)으로 지킨다. 다만 15분
  당김 때문에 tick의 시작 지연이 줄어드는 날에는 **연속 24시간 창**에 네 번째 시작이 그 차이만큼 안쪽으로 들어올 수 있다
  (00:15→06:40→16:00→다음 00:00). tick 없는 in-process scheduler는 성공 예약에만 당긴 폭을 되돌리며, 대기와 재기동 후 수집
  진입이 같은 유효 예정 시각을 쓴다. 실패·진행 중 claim의 예약에는 추가 15분을 적용하지 않는다. 지역 목록 부족의 재시도(2026-12-23)는 가격을 요청하지 않은 회차만 다시 하므로 하루 3회를 넘기지 않는다. 다만
  재시도로 늦게 성공한 다음 날에는 연속 24시간 창에 네 번째 전국 수집이 들어올 수 있다. 경보에 따른 추가 run을 두지 않는 이유는 [Dagster 복구 런북](../runbooks/dagster-recovery.md)에 있다.
- **export 유예(2026-11-24, 정책 변경)**: `REFERENCE_STALE_AFTER[opinet] = FUEL_STALE_AFTER(24시간) +
  FUEL_FETCH_TIMEOUT_SECONDS(3.5시간)` = 27.5시간. 위 틈 (1)을 닫는다. 공개 화면의 유가 신선도(`FUEL_STALE_AFTER` 24시간)는
  그대로이고, 27.5시간은 Map Valkey 데이터셋 max_age(48시간)보다 작다. 소비자에게는 "마지막 성공 뒤 24~27.5시간 구간의 주유소
  집합이 503 대신 200(`collection.last_attempt_failed=true`)"으로 보인다. Map ADR-106의 "24시간" 서술은 Map 쪽 후속 정정 대상이다.

## 5. 돌발 활성 집합의 0건 (2026-11-24 개정, INCIDENT-EMPTY-SET-20261124)

KREX 실시간 문자정보가 `count=0`·빈 목록을 정상 응답으로 돌려준 수집을 성공으로 받아 활성 집합 export가 0건 집합 200을
37회 냈다(직전 167~351건). 전국 활성 돌발·공사 0건은 상류 이상으로 본다: 돌발은 완결 증거가 있어도 직전 성공 건수와
비교하고, 0건은 한 번 다시 조회해도 비면 실패로 기록해 마지막 성공 집합을 유지한다(export 503). 0건이 아닌 급감은 두 완결
응답이 같은 건수일 때만 받는다. 옛 결정의 "빈 목록은 현재 돌발 없음" 해석은 이 개정으로 바뀌었다. 수집 쪽 세부는
[수집 기준](collection.md)에 있다.

## 6. 휴게소 계열 수집 (ADR-013 결정 4)

- **휴게소 기준정보**: data.go.kr `tn_pubr_public_rest_area_api`, 매일 03:40 → `rest_area_references`.
- **휴게소 주유소 현재 유가**: EX `curStateStation`, 4시간마다 → `rest_area_fuel_prices`.
- 두 원천은 전국 집합이므로 저장할 행이 0건인 수집은 성공이 아니라 실패로 남긴다(`EmptyRestAreaCollectionError`) — 그래야 export가
  빈 200이 아니라 503이 된다.
- 휴게소 자연키는 원천에 안정 ID가 없어 `name::route_name::direction`(strip→lower) — Map이 같은 원천에서 쓰던 규칙과 같다.
- 기준정보는 저장 전에 축소(현재 집합의 90% 미만)·자연키 붕괴(노선·방향 ≥50% → ≤1%)를 거부한다(2026-12-03, #334). 거부하면
  행·`last_success_at`이 그대로라 export는 직전 집합을 낸다 — **마지막 성공의 나이가 3일 안일 때까지만**이다. 그 뒤에는 503(Map stale)이
  되는 것이 의도한 동작이다. 해제 절차: 축소는 처음 거부한 실행에서 36시간 뒤 자동, 붕괴는 원천 수정 또는
  `COLLECTION_FIELD_COMPLETENESS_ACKNOWLEDGED_CSV`에 `krex_rest_area:<필드>`를 **1회** 넣고 수집이 받은 직후 제거(남겨 두면 가드와
  채움률 경보가 그 필드에서 꺼진다). 자세히는 [collection.md](collection.md#휴게소-기준정보-축소자연키-붕괴-가드2026-12-03-334).
- 기본 비활성(`REST_AREA_COLLECTION_ENABLED`)이다.

### 휴게소 먹거리 `rest-area-food` (2026-11-27, KREX 0615·0502)

Map ADR-127(휴게소·고속도로 주유소 상세의 한국도로공사 메뉴)을 위한 T1 export다.

- **수집**: `rest_area_food_collection_job`(매일 03:50 KST, source `krex_rest_area_food`, `KEX_EX_API_KEY`)이 0615 휴게소코드정보
  (1회, 전체)와 0502 휴게소 푸드메뉴(99행 페이지, 2026-11-27 74페이지)를 **한 transaction**으로 저장한다. 다음이면 실패로 남기고
  마지막 성공 집합을 그대로 둔다(그 집합의 나이가 3일 안이면 export 200):
  - 어느 한쪽이 0건,
  - 직전 성공 대비 코드 90%·메뉴 80% 미만(상류 일부 응답). 직전 집합 50행 미만이거나 **처음 거부한 실행**에서 36시간이 지났으면
    보지 않는다 — 원천이 정당하게 크게 줄면 하루 실패한 뒤 다음날 수집이 새 집합을 받는다(3일 stale 전에 풀린다). 2026-12-03까지는
    마지막 성공 기준이라 장애 뒤 첫 축소 배치가 거부 없이 받아질 수 있었다,
  - 원문 행 합계가 `count`와 다름, 또는 krex 엄격 파서가 버린 행이 1%를 넘음(그 아래면 그 행만 빼고 경고).
- **현재 집합은 이 데이터셋만 다르다**: 3일 재관측 여유를 두지 않고 마지막 성공 수집이 본 행 그대로를 낸다. 두 원천은 매 수집이
  전체를 주고 한 transaction으로 바뀌므로 "부분 수집으로 행이 사라진 것처럼 보이는" 경우가 없고(위 비율 하한이 막는다), 3일
  여유를 두면 원천에서 내려간 메뉴가 사흘 동안 Map 화면에 남는다.
- **남은 위험**: 0502는 74번에 나눠 읽는 동안 원천 snapshot이 아니다. 건수가 같은 채 행이 밀리면(삭제 하나 + 추가 하나) 한 행이
  하루 빠질 수 있다 — 화면에서 메뉴 하나가 다음 수집까지 보이지 않는 정도다. 원천 갱신 시각은 미확인이다(`lsttmAltrDttm`이 조회
  당일로 온다).
- **월간 추천 메뉴**는 같은 표준 코드의 마지막 완료분을 `items[].menu_recommendations`에 우선순위대로 최대 3개 담는다. 각 항목은 음식명 `name`과 공식 메뉴 일치 여부 `matched`로 구성한다. 도로공사의 `menus[].is_recommended` 표시는 별개다.
  - 0원 매장 안내는 원본 `menus`에 보존한다. 해당 방향에서 0원 행에만 남은 이름은 종전 문자열과 일치·미일치 추천에서 모두 제외한다. 가격 미상은 0원으로 간주하지 않는다. 안내만 남은 지점은 두 추천 배열을 비운다.
  - `true`와 종전 문자열은 이 방향의 현행 판매 목록에 띄어쓰기까지 같은 이름이 남아 있어야 제공한다. 한글 조합 차이는 NFC로 비교하고 표시는 공식 원문을 따른다. 단종된 메뉴를 미일치로 바꾸지 않는다. 기존 `items[].recommended_menus`에는 이 검사를 통과한 공식 메뉴명만 같은 순서로 담는다.
  - `false`는 해당 지점의 웹 추천 중 공식 메뉴와 연결하지 못한 음식이다. 판매 여부와 가격은 알 수 없다. 가격·설명 문장·링크가 섞인 이름을 제외한다. 해당 지점이나 식별된 반대편의 현행 메뉴·0원 안내와 공백 제거 후 NFC로 비교해 같은 이름이면 제외한다. 공백을 뺀 이름으로 공식 메뉴를 추정하거나 미일치 항목을 일치로 승격하지 않는다. 반대편이 다른 페이지에 있어도 같은 수집 세대에서 대조한다.
  - #415는 종전 문자열을 읽지만 #414는 새 객체 배열을 읽지 못한다. [롤백 제한](collection.md#월간-휴게소-추천-메뉴)을 확인한다.
  - 주유소, 판매 목록이 없는 지점, 추천 미수집·근거 부족은 두 배열 모두 비운다. 검색 실패와 응답 항목 전부 탈락 시에는 이전 완료분에 같은 검사를 적용한다. 추천 갱신 월은 도로공사 수집 시각과 독립적이므로 일괄 반영하려면 월간 작업 종료 후 Map 적재를 시작한다.
- **소비자 규칙**: 페이지마다 `collection.last_success_at`이 같아야 한 세대다. 다르면 처음부터 다시 받는다(Map
  `fetch_transport_rest_area_food`가 확인한다). Map 적재 job은 05:07 KST로 수집과 겹치지 않는다.

## 7. 503 실패 계약의 생산자 쪽 세부 (2026-11-24 개정)

Map 호출 감사(G1-F3·MC-01·T23-01·T23-10·RT-12·T1-07·RT-02·RT-04·WLH-09·G1-F4(a))의 생산자 쪽 변경이다. 결정 3의 현재 집합 의미와
돌발 정책(30분·실패 즉시 503·0건 정책)은 바꾸지 않았다. 바뀐 정책은 세 가지다: 유가 export stale 기준(24 → 27.5시간, 4절),
export 경로의 두 가지 500 → 503, T2/T3 55P03의 즉시 503 → 한 번 재시도. code 사전·힌트 값·소비자 처리는
[Map 인계](../map-service-exports-handoff.md#503-사유-code와-retry-after-2026-11-24)가 정본이고, 아래는 그 표에 없는 생산자 세부다.

- **형식**: transport 앱이 export에서 내는 모든 503 problem 본문에 가산 확장 `code`(UPPER_SNAKE)를 싣고 `Retry-After: <정수 초>`를
  준다(형식은 [ADR-005](../adr/005-versioned-rest-api-contract.md)). `type`/`title`/`status`/`detail`/`instance`와 한국어 `detail`
  문장은 그대로다. `code`의 뜻이 계약이고 `Retry-After` 값은 힌트다. 앞단 프록시가 만든 503은 이 계약 밖이다.
- **돌발 0건의 code**: 0건 수집은 실패로 기록되므로(`last_error`) 운영의 0건은 `EXPORT_INCIDENTS_NOT_CURRENT`다. `EXPORT_EMPTY_SET`은
  상태가 현재(실패 없음, 30분 안)인데 활성 행이 0건인 안전망 분기와 T3 완결 head membership 0건에서만 나온다.
- **`EXPORT_SOURCE_NOT_CURRENT`의 Retry-After 계산**: 수집 상태로 계산해 [60, 3600]초로 자른다. 진행 중인 수집(마지막 시작 > 마지막
  성공, 그 뒤 실패 기록 없음, 시작 뒤 예상 수행 시간의 3배 미만 — `app/core/problems.py`)은 `시작 + 예상 수행 시간 − now`(넘겼으면 300), 다음 예정이 미래면 `next_due_at − now + 예상 수행
  시간`, 예정이 없거나 지났으면 1800. 예상 수행 시간은 유가 2시간, 휴게소·휴게소 유가·휴게소 먹거리 10분, 공공 주차장 30분이다
  (`public_parking_routes.py`·`service_exports.py`). 휴게소 계열은 성공 때 `next_due_at`을 비우므로(`rest_area_collection.py`) 진행
  중이 아니면 1800이다. 유가 claim은 `next_due_at`을 시작 + 7시간 45분으로 옮기므로 예정 시각만 쓰면 이미 도는 복구 run을 몇 시간
  넘겨 짚었다 — 그래서 진행 중 분기를 먼저 본다. `EXPORT_NO_HISTORY`는 5분 주기 집합이면 300, 그 밖은 3600이다.
- **일시 DB 불가 → 503 `TRANSIENT_DB`(상태 코드 변경)**: export 경로에서 pool checkout timeout(`sqlalchemy.exc.TimeoutError`)·접속
  실패/접속 timeout·PG 기동 중(57P03)·관리자 종료(57P01/57P02)·접속 수 초과(53300)·연결 예외(class 08, 단 08P01 제외)·끊긴 연결은
  원인 불명 500 대신 503이다. DNS 해석 실패·TLS 오류는 설정 문제라 500이다. 원문(SQL·DSN·driver 문장)은 응답에 싣지 않고, 로그에는
  예외 종류·원인 종류/errno·SQLSTATE만 남긴다. 판정은 export 경로에만 거는 가장 안쪽 미들웨어(`app/core/export_guard.py`)가 한다 —
  **공개·관리 경로와 그 stream은 예전 그대로**(500)다. 관리 유가 화면은 가격 이력 경로의 어떤 503이든 "수집 이력 없음"으로 보여
  주기 때문이다(`fuel-station-history.tsx`). 그 밖의 DB 오류는 export에서도 500이다.
- **T4 문장 상한(#274)**: export 503에 `EXPORT_QUERY_TIMEOUT`을 싣는다. native 504는 그대로다.
- **T2/T3 snapshot 안의 statement timeout(상태 코드 변경)**: `SET LOCAL statement_timeout`(10초, 재시도는 남은 예산 이하)에 걸린
  57014는 500 대신 503 `EXPORT_PREPARE_TIMEOUT`이고 재시도하지 않는다.
- **55P03·40P01 한 번 재시도(정책 변경)**: 예전에는 admission 대기 lock_timeout(55P03)이 곧바로 503이었다(2026-11-19 artifact COPY
  보고서의 의도된 정책). 그때는 503에 사유가 없어 Map이 수 분 뒤 step 재시도로만 다뤘고, 요청 안에서 다시 시도하면 시도마다 15초
  예산을 새로 받아 Map read timeout(30초)을 넘길 수 있었다. 이제 두 시도가 **첫 시도 시작부터 잰 15초 예산 하나**를 나눠 쓰고, 남은
  예산이 `대기(0.3~1초) + lock_timeout(2초) + 여유(3초)` 이상일 때만 새 REPEATABLE READ로 한 번 더 시도해 앞 builder가 commit한
  본문을 재사용한다. 예산이 모자라거나 두 번째도 막히거나 재시도가 예산·statement timeout에 걸리면 `EXPORT_BUSY`다. 교착(40P01)도
  같다. RR 안의 advisory lock single-flight는 snapshot이 잡힌 뒤에 lock을 얻어 상대의 commit을 보지 못하므로 쓰지 않는다.
- **handler 전체 상한**: 15초 예산은 본문 구성 몫이고 재시도의 pool checkout 대기(최대 10초)는 덮지 않는다. 요청 전체는 T2/T3/T4
  handler 상한 25초(`ExportDeadlineRoute`)가 끊는다 — 본문 구성 중이면 `EXPORT_PREPARE_TIMEOUT`, 그 밖(pool·pre-ping·멈춘 PG)이면
  `TRANSIENT_DB`다. 보장하는 것은 "T2/T3/T4 응답이 25초 안에 200이거나 code 있는 503"이고 25초는 Map read timeout(30초)보다 작다.
  T1의 상한(25초)·55P03·57014 503은 8절의 T1 전송 개정이 둔다. 연결이 반쯤 끊겨 cleanup(rollback)까지 멈추는 경우는 이 상한이
  덮지 못한다(API 엔진에 클라이언트 `command_timeout` 없음).

### API DB 엔진 설정

- asyncpg 새 접속 상한 10초(기본 60초 > Map read 30초), pool checkout 상한 10초(기본 30초), `application_name`
  (`kor-travel-transport-api`/`kor-travel-transport-collector`). **pool checkout 상한은 엔진 전체라 공개·관리 경로에도 적용된다** —
  예전에 10~30초 기다려 성공하던 요청이 이제 10초에 500으로 끝난다. 장소 지도 입장 제한(MUI-02, #273, 머지됨)이 장소 지도 몰림을
  줄이지만, #273 없이 이 변경만 배포된 이미지에서는 장소 지도 몰림이 pool을 채워 이 500이 늘 수 있었다(배포 순서 이력).
- 서버 `lock_timeout`은 API 엔진에 두지 않는다 — 관리자 KRIC 매핑 저장은 기준 역 수집과 같은 advisory lock을, 관리자 좌표 보정은
  수집의 행 잠금을 의도적으로 기다린다. 짧은 대기가 맞는 경로는 이미 `SET LOCAL lock_timeout`을 둔다.
- `idle_in_transaction_session_timeout`·`transaction_timeout`은 어느 엔진에도 두지 않는다 — 공항·버스 기준정보·일반철도·KRIC
  시간표의 세션 advisory lease 연결은 `pg_try_advisory_lock` 뒤 commit하지 않아 run 내내 idle in transaction이다
  (`backend/app/db/session.py` 주석).

## 8. T1 전송 (2026-11-24 개정)

Map 호출 감사(T1-03·T1-04·T1-05·T1-06·T1-08·T1-09·RT-04)에 따른 T1의 전송 방식 변경이다(당시 5종. 2026-11-27의
`rest-area-food`도 같은 경로를 쓴다 — 6종). JSON 본문(필드·순서·값)과 현재 집합
의미, 200/503 판정은 바꾸지 않았다. 소비자가 볼 수 있는 차이는 네 가지다.

- **gzip**: `Accept-Encoding`이 gzip을 허용하고(q=0은 거절) 본문이 512B 이상이면 gzip level 1과 `Content-Encoding: gzip`. 모든 T1
  200 응답에 `Vary: Accept-Encoding`. gzip을 받지 않는 요청은 평문이다.
- **cursor 범위**: int4 PK 범위(0..2147483647) 밖이면 422(예전에는 DB bind 오류로 500).
- **상한과 503**: 한 요청은 `REPEATABLE READ READ ONLY` snapshot 하나에서 읽고, 문장마다 `statement_timeout` 20초·`lock_timeout`
  3초, 요청 전체에 25초 상한을 둔다. 잠금 대기(55P03)와 본문 구성 slot 대기 5초 초과는 `EXPORT_BUSY`(`Retry-After: 10`), 문장
  상한(57014)과 요청 전체 상한은 `EXPORT_PREPARE_TIMEOUT`(`Retry-After: 60`)이다. 소비자는 기존 503처럼 재시도하고 마지막 적재분을
  지우지 않는다.
- **끊긴 요청**: 본문 구성 slot을 얻었을 때 소비자가 이미 끊었으면 본문을 만들지 않는다(접근 로그 499).

구현과 측정은 [성능 기준](performance.md#map-t1-export-본문-구성과-연결-반납-2026-11-24)이다.

## 9. 배포 순서 기록 (2026-11-24 → 2026-11-25 해제)

`code`·`Retry-After`는 순수 가산이지만 export 경로의 500→503 두 가지(`TRANSIENT_DB`, `EXPORT_PREPARE_TIMEOUT`)는 상태 코드 변경이라,
소유자가 정한 "나이 기준 혼합" 정책을 가진 Map #1549가 운영에 배포되고 Map #1542도 같은 규칙을 유지할 때에만 배포하도록 보류했다.
2026-11-25 Map #1542(e2e7e66)가 #1549의 code 분류와 나이 기준 혼합을 흡수해 머지됐고 소유자가 보류를 해제했다. 상세는
[배포 런북](../runbooks/deployment.md#배포-보류해제됨-export-503-상태-코드-변경2026-11-24-pr-277)이다.

## 10. 오래 나오지 않은 주유소 (2026-12-22)

`GET /v1/service/transport/fuel-stations/unobserved`는 유가 자료에 90일 넘게 나오지 않은 주유소를 판정해 준다. 숨김과
"운영 여부 확인 필요" 표시는 PinVi가 하고, Map은 바꾸지 않는다. 구현은 `app/services/fuel_unobserved.py`다.

- **90일은 전국을 다 모은 KST 날짜로 센다.** 수집이 없던 날과 일부만 모은 날은 세지 않는다. 운영 기록(2026-10-19~12-22)에서 성공
  138회 중 9회는 약 5,800곳만 모았다. 그래서 성공 여부가 아니라 주유소 수가 최근 200일 최대의 95% 이상인지로 가린다.
- **판정할 수 없으면 `evaluation.status="unknown"`과 빈 목록을 준다.** 사유는 자료 없음(`no_collection`), 완전한 수집이 3일 넘게 없음
  (`collection_stale`), 완전한 날이 90일 이하(`insufficient_history`)다. 소비자는 아무것도 숨기지 않는다.
- **`items`에는 숨겨도 되는 곳만 넣는다.** 오래 안 나왔지만 판정하지 못한 곳은 `undetermined`에 따로 준다.
  - `region_not_collected`: 그 시군구의 같은 탭(주유소·LPG)이 마지막 완전한 수집에 하나도 없다. 두 탭에 나오던 곳은 두 탭을 모두 본다.
  - `mass_disappearance`: 마지막 관측일(KST)이 같은 곳이 20곳을 넘는다. 운영에서 실제로 사라진 곳은 하루 최대 5곳이었다. 수집이 여러 날 멈춘
    동안 폐업한 곳도 한 날로 모여 여기에 들 수 있다. 숨기지 않는 쪽이라 그대로 둔다.
- 페이지 없이 한 번에 모두 준다. `evaluation.item_count`와 `undetermined_count`가 두 배열의 항목 수다.
- 다시 관측되면 `last_seen_at`이 바뀌어 목록에서 저절로 빠진다. 저장하는 표시가 없으므로 되돌릴 것도 없다.
- 근거는 `raw_api_responses`의 `opinet_browser` 건수 행이다. 이 행을 보존 정리 대상에 넣으려면 판정 근거를 먼저 옮긴다.

소비자 규칙:

- 6시간마다 읽는다. 하루 한 번이면 조금만 늦어도 아래 24시간이 지나 숨김이 풀렸다 다시 걸린다.
- `items`만 숨긴다. `undetermined`와 목록에 없는 곳은 숨기지 않는다.
- 404(옛 버전이거나 되돌린 상태), 503, 시간 초과, 형식 오류(항목 수가 맞지 않는 경우 포함)는 모두 **판정 불가**다. "대상 0곳"으로 읽지 않고,
  이 응답을 근거로 아무것도 숨기지 않는다.
- 판정 불가일 때 직전 목록은 마지막 성공에서 24시간까지만 쓴다. 그 뒤에는 숨김을 모두 푼다.
- 성공 응답의 `evaluation.status="unknown"`은 판정 불가가 아니라 새 답이다. 직전 목록을 쓰지 않고 바로 숨김을 모두 푼다.

## 11. 여객선 항구와 계획 시간표 (2026-12-23)

`GET /v1/service/transport/ferry-ports`와 `GET /v1/service/transport/ferry-ports/{port_key}/timetable?date=`를 PinVi가 직접 읽는다. Map은
항구를 더 싣지 않는다(Map ADR-138). 구현은 `app/services/ferry_service.py`다.

- `port_key`는 Map 장소의 `transport_ref.port_key`와 같다(`data_go_kr_maritime:SEA…`).
- **장소 번호(`feature_id`)는 소문자 UUID이고 항상 있다. 한 번 정해지면 바뀌지 않는다.** 두 경로가 같은 값을 준다.
  - Map에 있던 137곳은 Map의 번호를 그대로 쓴다(`app/services/ferry_port_map_ids.csv`, 2026-12-23 추출). 옛 번호(`f_…`)는 `previous_feature_ids`로 준다.
  - 나머지는 `uuid5(NAMESPACE_URL, "kor-travel-transport:ferry-port:" + port_key)`다. 다시 수집하거나 DB를 새로 만들어도 같다.
  - 표의 행을 지우거나 규칙을 바꾸지 않는다. 저장된 여행이 항구를 잃는다.
- **좌표가 없는 항구도 전체 목록에는 있다**(`coord=null`). 어림한 좌표는 주지 않는다. 항로 안내 점(항만 가이드라인)과 추정 위치(`public_pier_estimate`)도 좌표로 주지 않는다.
- **원천에서 사라진 항구도 전체 목록에 남긴다.** 마지막 이름과 좌표, 마지막으로 본 시각(`retired_at`)을 준다. 저장된 여행이 열려야 하기 때문이다.
  영역·근처 검색에는 나오지 않는다. 다시 나타나면 `retired_at`이 null로 돌아온다.
- **전체 목록은 `next_cursor`가 null일 때까지 읽는다.** 모은 수가 `freshness.item_count`와 다르면 덜 받은 것이다. 덜 받은 목록으로 "없는 항구"라고
  판단하지 않는다. 읽는 중에 자료가 바뀌면 409이니 처음부터 다시 읽는다.
- **시간표는 계획이다.** 운항·결항은 이 원천에 없다. `operation_status_basis="timetable_only"`를 항상 주며, 소비자는 "운항 중"으로 표시하지 않는다.
- **비운항은 따로 받는 KOMSA 운항예보에서 붙인다**(2026-12-25, `app/services/ferry_forecast.py`). 출발편마다 `forecast_status`를 준다.
  - `not_operating`은 예보가 비운항이라고 한 편이다. `forecast_reason`은 원문 사유이고 없을 수 있다.
    구분이 "비운"인데 비운항 표시가 빠진 편은 비운항 사유까지 있을 때만 비운항으로 본다. 2026-12-25 예보에서 표시가 있는 "비운"은 모두 비운항이었다.
    구분과 표시가 어긋난 편(정상인데 결항 표시)은 `unknown`이다.
    `operating`은 예보가 운항이라고 한 편이며 실제로 떴다는 뜻은 아니다.
  - 출발 항구, 배 이름, 분까지의 시각이 모두 같은 예보가 하나일 때만 붙인다. 그 밖에는 모두 `unknown`이다. **`unknown`을 정상 운항으로 표시하지 않는다.**
  - 예보는 아침에 그날 것만 받는다. 그 전이나 다른 날짜는 `forecast_collected_at`이 null이고 모든 편이 `unknown`이다. 예보는 항로의 처음 항구만 적어
    중간 기항지의 편은 대부분 `unknown`이다.
- 도착 시각은 주지 않는다. 원천은 목적지가 여럿인 출발편에 도착 시각을 하나만 준다(2026-12-23 운영 1,004편 전부).
- 원천이 목적지마다 한 줄로 주는 것을 같은 배·같은 시각으로 묶는다. 기항 순서가 없어 목적지는 이름순이다. 운임 0은 뜻을 알 수 없어 null이다.
- `status`는 출발편이 없는 날(`no_departures`)과 아직 받지 못한 날(`not_collected`)을 가른다. 저장하지 않는 날짜는 422다.
- 오늘 자료는 30시간, 내일 이후는 8일이 지나면 `stale=true`다. 내일 이후는 처음 한 번만 받는다.

## 개정 이력

| 날짜 | 바뀐 것 | ADR-013 |
|---|---|---|
| 2026-10-02 | 최초 결정(T1 5종, 토큰 + peer, 현재 집합 503 계약) | 결정 1~6 |
| 2026-10-03 | Map은 OpenAPI를 pin·vendoring하지 않고 런타임에 엄격 검증(Map ADR-106) | 결정 6 |
| 2026-10-23 | 참조 데이터는 마지막 성공의 나이로 판정, `last_attempt_failed` 추가(3절). 유가 다음 예정을 시작 기준으로(4절) | 결정 3 |
| 2026-10-23 | T4 가격 이력 요청 시 프록시 | "2026-10-23 추가" |
| 2026-11-24 | 돌발 활성 집합 0건은 실패(5절) | 결정 3 |
| 2026-11-24 | 503 `code`·`Retry-After`, 일시 DB 불가 503, 55P03 재시도, 유가 유예 27.5시간, API 엔진 상한(4·7절) | 결정 3 |
| 2026-11-24 | T1 전송: gzip·cursor 422·snapshot 상한 503·끊긴 요청(8절) | 결정 1 |
| 2026-11-24 | 유가 실패 경로도 시작 기준 예약을 보존한다는 사실 정정(4절) | — |
| 2026-11-25 | 503 상태 코드 변경 배포 보류 해제(9절) | — |
| 2026-11-27 | `rest-area-food` 추가, 이 dataset만 재관측 여유 없음(6절) | 결정 1·3 |
