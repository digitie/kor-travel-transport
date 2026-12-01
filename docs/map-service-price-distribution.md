# Map service 주유소 가격 등급·지역 비교 API(T4)

2026-12-02 추가. PinVi 주유소 상세 시트가 fuel web(공개 유가 지도)과 같은 내용 — 유종별 등급 배지("B+ 조금 싸요"),
시군구·시도·전국 평균 대비 링 게이지, 시군구 가격 분포 — 을 보이도록 Map이 요청 때 프록시하는 경로다. 가격 이력(T4,
[가격 이력 계약](map-service-price-history.md))과 같은 자연키·인증·오류 봉투·ETag 관례를 따른다. 새 표·사전집계·원천 조회는 없다.

`GET /v1/service/exports/fuel-stations/{station_key}/price-distribution?product_code=`

- `station_key`는 주유소 export의 `natural_key`(오피넷 uni_id, 선행 0 유지)이고 가격 이력 export와 같은 키·같은 조회다
  (`identity_key = 'station:' + station_key`, 유니크 인덱스 1행). 인증은 상위 service router(토큰 + peer CIDR)를 상속한다.
  미인증·허용 대역 밖은 code 없는 404(경로를 숨긴다)다. 그 밖의 404 problem은 가산 `code`로 가른다
  (모두 `Cache-Control: private, no-cache`):

  | code | 뜻 | Map 처리 |
  | --- | --- | --- |
  | `STATION_NOT_FOUND` | 모르는 자연키(안정 ID 없는 주유소 포함) | 비교 영역을 숨긴다 |
  | `STATION_REGION_UNKNOWN` | 주유소는 있으나 시도·시군구 정보가 없어 지역 비교를 못 한다 | 비교 영역을 숨긴다(다음 수집이 고칠 수 있다) |
  | `STATION_NOT_PRICED` | 주유소는 있으나 현재 공개 세대에 이 주유소의 가격이 하나도 없다(폐업·이번 세대 미수집) | 비교 영역을 숨긴다. 다음 세대에서 풀릴 수 있어 오래 캐시하지 않는다 |

  `STATION_NOT_PRICED`는 200 "등급 없음"(빈 `product_grades`)으로 주지 않는다 — 소비자가 그 200을 정상 결과로 캐시하지
  않게 하려는 것으로, 공개 세대 없음 503과 같은 이유다.
- `product_code`(선택): 비교·분포를 계산할 유종 하나. **다섯 값만 받는다** — B027 휘발유, D047 경유, B034 고급휘발유,
  K015 LPG, C004 등유. 그 밖의 값은 소문자(`b027`)·앞뒤 공백·빈 값(`product_code=`)까지 모두 422다(빈 값을 생략으로
  보지 않는다 — 기본 유종을 원하면 매개변수를 빼고 보낸다). 아무 문자열이나 받으면 공유 전국 가격 색인 cache(16칸)를
  밀어낸다.
  생략하면 B027이고, 그 주유소가 현재 공개 세대에서 휘발유를 팔지 않으면 경유→고급휘발유→LPG→등유 순으로 처음 파는
  유종이다. 이 선택은 계산 전에 그 주유소의 공개 세대 유종을 한 번 읽어(기본키 앞부분 조회) 정하므로 계산은 한 번이다.
  명시한 유종은 바꾸지 않는다(팔지 않으면 아래 `sells_product=false`). 실제로 계산한 유종은 `distribution.product_code`다.
- 본문 `distribution`은 공개 `GET /v1/transport/fuel/price-distribution?station_id=&product_code=`와 **같은 함수·같은 schema**
  (`FuelPriceDistributionResponse`)다. 필터는 없음(공개 화면 기본)이다. 두 경로가 어긋날 수 없게 schema를 새로 만들지 않았다.
  `distribution.station.station_id`는 transport 내부 정수 id라 Map은 쓰지 않는다(키는 `station_key`).
- 한 시트에 필요한 것을 한 번에 준다.
  - `station.product_grades[]`: 이 주유소가 파는 **모든 유종**의 같은 시군구 안 위치(`price`, `percentile`, `grade`, `grade_label`,
    `sufficient`, 시군구 `station_count`·최저·평균·최고). 고른 유종이 먼저다. 유종 배지용.
  - `station.comparisons[]`: 고른 유종의 시군구·시도·전국(`scope` = `sigungu`/`sido`/`nationwide`) 비교 — 평균 대비 `difference`(원),
    `percentile`, `grade`. 링 게이지용.
  - `sigungu`: 고른 유종의 시군구 분포(`histogram[]` 1·2·5×10^k원 폭 반열린 구간, `quantiles[]` 0~100% 10단위, `bin_width`). 분포 다이얼로그용.
  - `grade_rule[]`, `minimum_sample`(3): 등급 표. 규칙 정본은 `backend/app/services/fuel_price_distribution.py` `GRADE_RULE`이다.
- **표본 부족은 200이다.** 범위의 주유소가 `minimum_sample` 미만이면 그 비교는 `sufficient=false`, `grade=null`,
  `grade_label=null`(백분위·평균은 그대로)이고 `sigungu.sufficient=false`면 분포 그래프를 그리지 않는다.
  고른 유종을 팔지 않거나 이번 세대에 가격이 없으면 `station.sells_product=false`, `price=null`, `comparisons=[]`이며
  `product_grades`는 그대로 준다.
- 공개 유가 통계 세대가 아직 한 번도 없으면 503 problem **`code=EXPORT_NO_PUBLISHED_STATISTICS`**,
  `detail="공개된 유가 통계 세대가 없습니다."`, `Retry-After: 3600`이다. 이 503에는 **`meta`가 없다**(가격 이력의
  `EXPORT_NO_HISTORY` 503이 싣는 `meta.source_status=failed`와 다른 code다). Map은 일시 상태로 다루고 Retry-After 뒤 다시 묻는다
  (프록시라면 `upstream_unavailable`로 내리면 된다). 일시 DB 불가는 다른 export처럼 503 `TRANSIENT_DB`, handler 전체 상한(25초)
  초과도 503이다.
- **시간 상한**: 한 요청은 REPEATABLE READ 한 snapshot에서 읽고(유종 선택과 계산이 같은 세대를 본다) 문장마다
  `SET LOCAL statement_timeout = 12000`(12초, `DISTRIBUTION_STATEMENT_TIMEOUT_MS`)을 건다. 가격 이력(3초)보다 긴 것은 전국 가격
  색인 첫 적재(유종당 약 1.1만 행, 세대·유종별 10분 프로세스 cache)를 덮기 위해서다. 넘으면(운영자 취소 57014 포함) rollback 뒤
  503 `EXPORT_QUERY_TIMEOUT`, `Retry-After: 5`, `meta` 없음이다(로그 `price distribution query canceled …`). 요청 전체는 handler 상한
  25초가 끊는다. **Map의 이 경로 read timeout은 30초로 둔다**(최소 15초) — 가격 이력 client 기본 5초를 그대로 쓰면 cache가 식은
  첫 요청이 transport의 code 있는 503 대신 Map 쪽 timeout으로 끝난다. cache가 데워진 요청은 수십 ms다.
- `meta`: `generated_at`(응답 생성), `source_collected_at`(계산에 쓴 공개 세대 = `distribution.generated_at`), `source_status`
  (세대가 24시간을 넘으면 `stale`, 아니면 `ok`), `item_count`(= `product_grades` 개수). 새 수집이 공개 대기 중이면
  `distribution.update_pending=true`다.
- weak ETag(`meta.generated_at` 제외한 본문), `If-None-Match` 일치 시 304, 512바이트 이상 gzip(level 1), `Cache-Control: private, no-cache`,
  DB 연결 반납 뒤 JSON/gzip 구성 — 가격 이력과 같은 `_response`다. 계산은 같은 공개 세대 안에서는 결정적이라 세대가 바뀌기 전에는 304다
  (세대가 바뀌거나 `source_status`가 바뀌면 200·새 ETag). **304도 계산 비용은 같다** — ETag는 계산 결과에서 만들므로 서버는 매번
  조회·계산하고 본문 직렬화·전송만 아낀다. 서버 부하를 줄이려면 Map이 공개 세대 주기(약 8시간) 안에서 짧게 캐시한다.

```json
{"meta":{"generated_at":"2026-12-02T03:00:01Z","source_collected_at":"2026-12-02T01:10:00Z","source_status":"ok","item_count":2},
 "station_key":"A0000104",
 "distribution":{"product_code":"B027","generated_at":"2026-12-02T01:10:00Z","update_pending":false,"minimum_sample":3,
  "sido_value":"01","sigungu_value":"0101","sido_name":"서울","sigungu_name":"종로구",
  "grade_rule":[{"grade":"A+","label":"제일싸요","percentile_below":10.0},"…",{"grade":"D","label":"제일 비싸요","percentile_below":null}],
  "filters_applied":[],
  "sigungu":{"scope":"sigungu","label":"종로구","station_count":5,"minimum_price":1600.0,"average_price":1690.0,"maximum_price":1800.0,
   "sufficient":true,"bin_width":20.0,"histogram":[{"start":1600.0,"end":1620.0,"count":1},"…"],"quantiles":[{"percent":0,"price":1600.0},"…"]},
  "sido":{"scope":"sido","label":"서울","station_count":7,"minimum_price":1600.0,"average_price":1764.29,"maximum_price":2000.0},
  "nationwide":{"scope":"nationwide","label":"전국","station_count":10,"minimum_price":1500.0,"average_price":1700.0,"maximum_price":2000.0},
  "station":{"station_id":104,"name":"주유소104","price":1700.0,"sells_product":true,"products":["B027","D047"],
   "comparisons":[{"scope":"sigungu","label":"종로구","station_count":5,"minimum_price":1600.0,"average_price":1690.0,"maximum_price":1800.0,
     "price":1700.0,"difference":10.0,"percentile":60.0,"grade":"C+","grade_label":"조금 비싸요","sufficient":true},"…sido","…nationwide"],
   "product_grades":[{"product_code":"B027","scope":"sigungu","percentile":60.0,"grade":"C+","grade_label":"조금 비싸요","…":"…"},
     {"product_code":"D047","scope":"sigungu","percentile":50.0,"grade":"B","grade_label":"평범해요","…":"…"}]}}}
```

## 주유소 export의 인증 표시 필드

같은 날 T1 `GET /v1/service/exports/fuel-stations` item에 가산 nullable 필드 두 개를 더했다(기존 필드·순서 의미 변화 없음).

- `is_electronic`: 오피넷 석유 거래상황 **전산보고** 주유소 표시(`KPETRO_DP_YN`). fuel web의 "전산보고" 배지.
- `is_kpetro`: 한국석유관리원(KPETRO) **품질인증** 프로그램 협약 표시(`KPETRO_YN`). fuel web의 "품질인증" 배지.

둘 다 원천에서 확인되지 않으면 null이다. false(확인된 아님)와 null(미확인)을 구분한다. 품질인증은 검사 성적·무위험 보증이 아니다
([타당성 보고서](reports/2026-11-01-fuel-analysis-feasibility.md)).

검증: `backend/tests/test_service_price_distribution.py`(공개 응답과 동일·유종 선택·휘발유 미판매 fallback과 계산 1회·표본 부족·
ETag/gzip·세대 교체 시 ETag 변경·stale·404 code 셋·422(모르는 값·소문자·빈 값·공백)·세대 없음 503·인증), `test_service_exports.py`(두 필드). Map 쪽 소비(프록시·PinVi 시트)는 Map 소유 후속이다.
