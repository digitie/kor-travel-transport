# 아키텍처

관리 Dagster 화면의 실행 상세에서 공통 **오류 로그만 보기**를 켜면 현재 불러온 실행 실패·단계 실패 내역이 표시된다. 다음 내역을 불러와도 필터가 유지된다.


## 통합 교통정보 목표

`kor-travel-transport`는 국내 여행에 필요한 교통정보를 provider 라이브러리로 주기적으로
수집하고 PostgreSQL에 원본과 정규화 스냅샷으로 보존한 뒤, 외부 OpenAPI와 저장 데이터
기반 내부 통계로 즉시 제공하는 통합 라이브러리/API다. 공항 주차는 기존 사용자 화면을
제공하는 한 영역일 뿐이며, 고속도로·철도·도시철도·여객항구·배편을 같은 수집/저장/조회
경계에 단계적으로 추가한다.

## 구성

### 백엔드

- FastAPI API 서버
- 무제한 주차 이력은 PostgreSQL 원본의 재생성 가능한 읽기 캐시를 사용한다.
  최대 30초 반영 지연을 허용하며, 확인이 오래되면 직접 조회로 돌아간다.
- SQLAlchemy 2 기반 비동기 데이터 접근
- PostgreSQL 18 저장(운영 공용 instance, 2026-11-28 운영 transport DB에서 `version()` 18.6 aarch64 확인; CI도 18), Alembic migration
- SQLite는 legacy import와 빠른 단위 테스트에만 사용
- 수집, 분석, 요금 계산, 비행편 마커, 통합 교통정보 API 제공

### 프론트엔드

- Next.js App Router
- React + TypeScript
- 모바일 / 데스크톱 반응형 대시보드

공항 주차장 관리자의 `/parking`은 기존 `frontend/src`를 내부 `@kor-travel/parking-ui` file 패키지로 설치해
같은 뷰·차트·API를 재사용한다. 공개 앱의 네 라우트는 유지하며, 인증 프록시·설치/스타일 경계는
[공항 주차장 뷰 이식 원장](../reports/2026-10-25-admin-airport-parking.md)을 따른다.
관리자·캐시 갱신·공동운항 SDK 소비의 최종 소스와 검증/운영 인계는
[2026-10-26 통합 수용 기록](../reports/2026-10-26-parking-admin-integration-acceptance.md)에 모은다.

2026-10-25 [웹·Android/iOS 조사](../research/2026-10-25-mobility-ux.md)와
[지도·이용 흐름 설계](../design/2026-10-25-mobility-improvements.md)는 후속 계획이다.
작은 UI 부분은 [첫 수정 묶음](../reports/2026-10-25-admin-ui-compact-batch.md)에서 적용하며,
가용 지도 높이·철도/주차 데이터·개별 주유소 이력 등의 전체 수용은 미완이다.
기존 admin 메뉴/조회 구조를 유지하고 공용 Map 작업면·프로젝트 톤·필요한 API를 보완한다.
소스 머지 이력과 실제 시간표/주차 데이터·운영 화면 수용을 구분한다.

### 실행 환경

- Docker Compose 기준
- 개발 검증: WSL2 + Docker
- 운영: `digitie@192.168.1.14`에서만 Docker/PostgreSQL 실행
  - PostgreSQL은 `docker-compose.db.yml`로 앱과 분리된 독립 컨테이너에서 운영(T-032)
  - Manager 공용 PostgreSQL `127.0.0.1:11000`, RustFS `127.0.0.1:12101`
  - public web `14002`, public API `14001`; backend는 host-network에서 `14001`을 직접 수신
  - Dagster code-server `127.0.0.1:14005`(location `kor-travel-transport`). schedule·queue·UI는 Manager 공용 Dagster
    제어 평면(webserver `127.0.0.1:11002`, gateway `https://dagster.digitie.mywire.org`)이 맡는다. 옛 전용 webserver
    `14004`·gateway `14003`은 `legacy-dagster` profile(되돌리기용)이다 — [shared-db-dagster.md](shared-db-dagster.md)
- live E2E 기준 origin: `https://pr.digitie.mywire.org`
- 외부 API 기준 origin: `https://pr-api.digitie.mywire.org`
- 현재 Transport는 Manager의 Odroid 대상과 NVMe 정본을 사용한다. 과거 n150 배포는 이력이며 현재 절차는 배포 런북·ADR-014를 따른다.

## 수집 흐름

1. `CollectionService`가 공공데이터 API를 호출한다.
2. 원본 응답은 `raw_api_responses`에 저장한다.
3. 파싱 결과는 `airports`, `parking_lots`, `parking_snapshots`에 반영한다.
4. 분석 API는 `parking_snapshots`를 기반으로 계산한다.

주차 원본 48시간·통계 영구 보존 정책을 위해 `parking_statistics_archive_job`이
별도 10분 영구 통계를 검산해 보관하는 선행 경로를 추가했다. 적재는 매일 자동(05:10 KST, 2026-12-01까지 주 1회)이고 원본 삭제는 없으며,
기존 분석 읽기·API 계약 전환 후에만 정리를 열 수 있다. [설계·수용 범위](parking-retention.md).

공항 Dagster 수집도 원본 commit 뒤 기존 기본 분석 캐시를 갱신한다. 부분 성공분은 유지하고
캐시 실패는 원본과 별도 transaction으로 처리한다. 캐시는 scope별 새 적재가 있거나 생성10분을
넘으면 직접 계산으로 돌아간다. 재집계는 기존 airport advisory key와 첫 조회 전 watermark를
사용한다. [재현·동시 적재·검증 범위](../reports/2026-10-25-parking-analytics-refresh.md).

통합 교통정보 흐름은 별도 `TransportCollectionService`가 담당한다.

1. `python-krex-api`로 고속도로 소통(`traffic.flow`)과 돌발(`traffic.incident`)을
   조회한다.
2. 최신 `python-opinet-api`의 `OpinetBrowserCollector`로 지역별 주유소/유가 화면을
   수집한다. Playwright가 수집한 지역·주유소·유종·편의정보와 행 단위 원본 필드를 PostgreSQL에
   저장한다.
3. 실행 단위는 `collection_runs`에 `transport_dagster_highway` 또는
   `transport_dagster_fuel`로 기록하고, 원본 요약은
   `raw_api_responses`, 정규화 결과는 `highway_*_snapshots`, `fuel_*` 테이블에 저장한다.
4. 소스별 시작/성공/다음 예정/오류 상태는 `transport_collection_states`에 남긴다.
5. 조회 API는 저장된 스냅샷만 읽으며 `/v1/transport/statistics`는 같은 원본 스냅샷에서
   기간별 속도·돌발·유가 통계를 계산한다.

수집 소스는 기관별로 분리한다.

- `kac_parking`: 한국공항공사 `15056803`
- `kac_fee`: 한국공항공사 `15038474`
- `incheon_parking`: 인천국제공항공사 `15095047`
- `incheon_fee`: 인천국제공항공사 `15095053`

한국공항공사 주차 API가 한도 초과 상태이면 한국공항공사 주차/요금 소스는 건너뛰지만, 인천공항 전용 소스가 활성화되어 있으면 같은 수집 실행에서 계속 호출한다.

비행편 운항 정보는 주차장 스냅샷 수집 흐름과 분리한다. `/v1/flights/status` 호출 시 공항 코드에 따라 한국공항공사 `15158625` GW 또는 인천국제공항공사 `15112968` 도착/출발 엔드포인트를 조회한다. 응답은 짧게 캐시해 하루 흐름 오버레이와 교통 관리자 출도착 정보로 제공한다.

## 스케줄러

- n150 운영에서 `SCHEDULER_MODE=dagster`와 `ENABLE_SCHEDULER=true`는 FastAPI 내부 task를
  시작하지 않고 Dagster daemon의 schedule을 활성화한다.
- `realtime_collection_job`은 5분마다(KST 1·6…56분) 고속도로 소통·돌발 → 공항 주차·요금을 **한 run·한 프로세스**에서 차례로
  수집한다(두 사슬은 독립이라 한쪽의 예외가 다른 쪽을 막지 않지만, 느림·프로세스 장애는 두 원천이 함께 겪는다 —
  [run 기동 비용 보고서](../reports/2026-12-11-dagster-run-overhead.md)). transport job은 `in_process` executor다(step마다 자식
  프로세스를 띄우지 않는다). 재시도 대기가 있는 유가 두 job만 multiprocess다(대기 중 종료 요청을 바로 처리). `fuel_collection_job`은
  매일 00:33, 06:07, 12:14, 18:48에 실행한다. 한국 날짜로 마지막 성공일부터 `rail_reference_collection_job`은 원천별 15일 뒤,
  `general_rail_timetable_collection_job`은 3일 뒤에 다시 수집한다. 시간표 실패 시 다음 날 재시도한다.
  `maritime_reference_collection_job`은 3일
  주기로 실행한다. `ferry_timetable_collection_job`은 4시간마다 오늘을 포함한 10일 운항일
  DB 범위를 보충한다. 한 run의 provider 호출은 280건으로 제한하고, 배치 전용 2초 간격과 최대 15초
  요청 timeout을 포함해 3시간 30분 예산 안에서 Dagster 4시간 상한보다 여유 있게 중단 없이
  재개하며, 최초 누락 범위 외에는 당일과 새 미래 운항일만 provider에서 갱신한다.
  `bus_reference_collection_job`은 매일 실행을 평가하되 마지막 성공 뒤
  실제 72시간이 지나기 전에는 provider를 호출하지 않는다.
- FastAPI는 읽기 API만 제공하며 manual collection은 운영에서 비활성화한다.

통합 교통정보 수집은 Dagster code-server의 job으로 실행된다. 주차 수집과 같은 프로세스에
있지 않으며 lock·실행 기록·API 상태를 분리한다.
유가·고속도로의 `failed`/`partial_success` 결과는 저장 커밋과 provider 종료 후
Dagster 실패로 전파한다. 성공분과 호출 유예를 보존하며 자동 재시도하지 않는다.
고속도로와 유가도 별도 세션/트랜잭션과 PostgreSQL advisory lock(420040/420041)을
사용하므로 전국 브라우저 탐색이 고속도로 저장을 막지 않는다. 잠금은 예약과 유가 저장
트랜잭션에 사용하며 완료 체크포인트 재개도 최신 source 확인 뒤 직렬 저장한다. 외부 조회 중에는 DB 연결과
트랜잭션을 점유하지 않는다. 전체 수동 실행은 두 잠금을 같은 순서로 잡는다.
고속도로 조회는 소스별 최대 120초(전체 안전 상한 240초), 전국 유가 조회는 최대 3.5시간(12,600초, 2026-10-23 상향) 후 취소한다. 예약 기간은 조회
제한보다 길게 두며, 취소·재시작에도 유가의 예약(다음 정기 시각)을 유지한다. 고속도로 다음
예정 시각은 성공 시 시작 시각에 설정 주기를 더해 계산하고(정기 schedule tick이 띄운 Dagster run은 시작 대신 tick 시각 +
주기 − 30초 — 기동 지연의 흔들림으로 다음 tick을 건너뛰지 않게, 2026-11-24),
scheduler는 DB의 남은 대기 시간을 사용해 미세한 tick 차이로 한 주기를 건너뛰지 않는다.
유가도 다음 예정을 수집 **시작**에서 잰 다음 정기 시각 - 15분으로 잡아(2026-10-23, 2026-12-25) 수집이 1~2시간 걸려도
다음 정기 tick을 건너뛰지 않는다. 실패 시에도 외부 조회 전 확정한 시작 기준 예약을 유지하며
실패 완료 시각에서 다시 재지 않는다. 정상 실패에도 같은 15분 tick 여유를 두며
in-process는 이를 되돌려 정기 시각에 돈다. 정기 시각은 `FUEL_REGULAR_TIMES`가 정하고, transport는 `collect_once`를
직접 부르므로 provider의 실행 간격 설정은 적용되지 않는다. 하루 4회는 Dagster의 정기 tick이 지키고(실패 뒤 자동·관리자 재시도는 더할 수 있다 — [수집](collection.md); 연속 24시간 창으로는 다섯 번째 시작이
조금 안쪽으로 들어올 수 있다, [service export 계약 §4](service-exports.md#4-유가-수집-주기와-export-유예)), in-process scheduler는 15분을 되돌려 기다린다.
유가 scheduler는 다음 예정 시각까지 기다리므로 5분마다 불필요한 skipped 실행을 만들지 않는다.
결과(성공·실패)를 남기지 못하고 끝난 Dagster 유가 시도(op 밖 프로세스 종료·실패 기록 commit 실패)는 회수 sensor가
회수 직후 상태 행에 `실행 소실` `last_error`만 남긴다(성공 시각·예약 불변, 2026-11-24 감사 G1-F5). 관리자 재시도는 같은
규칙(`lost_fuel_claim_owner`)으로 그 시도를 실패로 보고 예약을 옮기지 않은 채 이어 한다(sensor 기록 전이어도). 같은 sensor
tick이 오피넷·휴게소 유가의 신선도 경고·위험·만료 줄(`transport_fuel_freshness.*`)을 남긴다(G1-F6). 경보로 유가 run을 더
띄우지는 않는다 — `docs/runbooks/dagster-recovery.md`.

Provider의 영속 체크포인트는 완료 지역과 요청 예산을 보존해 미완료 지역부터 재개한다.
완료된 결과의 저장만 실패했으면 외부 조회 없이 원래 시각의 스냅샷 저장을 재개한다.
최신 유가는 원본 upsert의 RETURNING 값으로 작은 묶음씩 갱신하며, 원본·최신 가격·성공
상태의 같은 transaction commit 뒤에만 체크포인트 소비 완료를 기록한다.
진행 INFO는 유가 op 안에서만 허용하고 원래 로거 수준을 복구한다. 저장 DB의 정본은
PostgreSQL이며 provider의 재생 가능한 로컬 체크포인트를 API·통계 원본으로 조회하지 않는다.
[상세 실패·재개 계약](../reports/2026-10-24-opinet-resume-review.md).

주의:

- 저장 중복 기준은 `parking_lot_id + observed_at + source`다.
- 따라서 수집 호출은 정상이어도 원본 `observed_at`이 변하지 않으면 `snapshot_count=0`이 나올 수 있다.
- 이 경우는 실패가 아니라 중복 방지 동작이다.

## 시각 처리와 수동 수집

- DB 저장 기준은 UTC다.
- API 응답 시각도 UTC ISO 8601 문자열로 내려준다.
- 프론트엔드는 이를 KST로 변환해 표시한다.

화면에서 구분해 봐야 하는 시각:

- `데이터 기준 시각`
  - 원본 데이터가 실제로 관측된 시각(`observed_at`)
- 수집기 동기화 시각
  - 전체 시스템 기준 가장 최근 저장 시각(`latest_snapshot_collected_at`)
  - API/운영 점검 전용이며 메인 화면에는 표시하지 않는다.

수동 수집 규칙 (로컬 개발 전용):

- `ENABLE_MANUAL_COLLECT=true`일 때만 `POST /v1/admin/collect`가 열리고, 관리자 토큰을 아는 운영자가
  호스트에서 직접 호출한다. 공개 웹 UI에는 수동 수집 버튼이 없다(ADR-012). public n150에서는 endpoint도 비활성화된다.
- 수동 수집 제한은 `manual_collect_min_interval_seconds`를 따른다.
- 운영에서는 마지막 적재 후 `MANUAL_COLLECT_MIN_INTERVAL_SECONDS`가 지나지 않았으면
  백엔드가 수동 수집을 막는다.

관련 문서:

- [collection.md](collection.md)
- [current-state.md](../current-state.md)

## 주요 백엔드 모듈

- `backend/app/main.py`
  - FastAPI 앱과 라우트
- `backend/app/services/collection.py`
  - 수집 실행과 저장
  - KAC/IIAC 주차 현황·주차요금의 조회와 원천 해석은 모두 형제 라이브러리 `python-krairport-api`(`krairport`)가
    한다([ADR-004](../adr/004-krairport-provider-library.md), 2026-12-02). `_safe_fetch`가 원문을
    `RawApiResponse`로 남긴 뒤 SDK parser로 해석하고, `KrairportParseError`는 그 원문의
    `parse_status=failed`·`parse_error`와 실행 오류(`CollectionRun.error_message`)로 남는다.
- `backend/app/services/parking_records.py`
  - SDK가 해석한 주차 관측·요금표를 저장 도메인(`ParsedParkingObservation`·`ParsedFeeRule`)으로 옮긴다
  - DB 주차장 식별자(`KAC_LOT_SOURCE_IDS`·명칭 slug), 이력 관측시각 정밀도(IIAC 분 단위), KAC 혼잡률
  - 원천 필드는 읽지 않는다
- `backend/app/services/analytics.py`
  - 시계열, 요일 x 시간, 임계치 집계
- `backend/app/services/fee_calculator.py`
  - 주차 요금 계산
- `backend/app/services/flight_status.py`
  - 한국공항공사 `15158625` / 인천공항공사 `15112968` 비행편 출도착 조회, 정규화, 캐시
  - `KrairportFlightStatusClient`가 형제 라이브러리 `python-krairport-api`(`krairport`)를
    통해 fetch를 수행한다(`T-029`,
    [ADR-004](../adr/004-krairport-provider-library.md)). KAC·IIAC 모두
    `KrairportClient.flight_status()`의 typed `Flight`를 사용한다(자체 HTTP·파서 없음). 필드·시간·페이지·
    공동운항 관계 파싱과 검증은 provider가 담당하며 소비자는 대표 편명·방향·예정시각으로 공동운항 마커를 묶는다.
    라이브러리 예외(구조 이탈 `KrairportParseError` 포함)는 `upstream_error`, 호출 제한은 `rate_limited`다.
- `backend/app/services/holidays.py`
  - 한국천문연구원(KASI) 특일 정보(`15012690`) 조회, 월별 캐시
  - `KasiHolidayClient`가 형제 라이브러리 `python-kasi-api`(`kasi`)의 `KasiClient.holiday_month()`로
    한 달을 조회한다([ADR-006](../adr/006-kasi-provider-library.md)). HTTP·결과코드·페이지 순회·
    `totalCount` 완전성·행 형식 검증은 kasi가 맡고, transport는 `Holiday`를 `HolidayItem`으로 옮긴다.
    `KasiError`(형식 어긋남 `KasiParseError` 포함)는 그 달을 `upstream_error`로 기록한다.

## 분석 API

모든 경로는 `/health`를 제외하고 `/v1` 아래에 있다([ADR-005](../adr/005-versioned-rest-api-contract.md)).
에러 응답은 RFC7807 `application/problem+json`이다([에러 응답 계약](#에러-응답-계약problemjson)). 기계 정본은
`docs/openapi.json`(`scripts/export_openapi.py`로 재생성).

- `GET /health`, `GET /readyz`, `GET /version` — 비버저닝 고정
  - `/health`는 프로세스가 살아 있는지만 본다(DB를 읽지 않는다). 배포 도구가 `release_sha`와 `reference_payload_fingerprint`를 읽는다.
  - `/readyz`는 DB에 닿지 않으면 503이다. 컨테이너 healthcheck, 배포의 기다리기, 공개 화면의 상태 확인이 이것을 본다.
  - `/version`은 이미지를 만든 커밋을 준다. 공개 게이트웨이는 열지 않는다.
- 지도 범위와 중심의 질의는 `min_lon,min_lat,max_lon,max_lat`과 `center_lon,center_lat`이다(장소 지도, 전기차 지도와 목록).
  옛 이름(`min_longitude` 등)도 받는다. 한 요청에 두 벌을 섞으면 400, 일부만 주면 422다.
- `GET /v1/parking/current`
  - 현재 주차 현황
- `GET /v1/parking/analytics/timeseries`
  - 최근 N일과 `start_date`/`end_date` 범위 조회의 기본 간격은 모두 10분이다.
    `interval_minutes`를 명시하면 그 값(10~60분)을 그대로 사용한다.
- `GET /v1/parking/analytics/by-hour`
  - 시간대별 단순 평균
- `GET /v1/parking/analytics/by-weekday`
  - 요일별 단순 평균
- `GET /v1/parking/analytics/by-weekday-hour`
  - 요일 x 시간 상세 평균
- `GET /v1/parking/analytics/threshold-events`
  - 10대 / 50대 임계치 진입 / 회복
- `GET /v1/parking/analytics/threshold-insights`
  - 요일별 대표 임계 진입 시각 / 날짜별 진입 히스토리
- `GET /v1/dashboard/bootstrap`
  - 공항·현재 현황·수집기·공휴일 요약을 초기 화면용으로 묶어 반환
- `GET /v1/dashboard/analytics`
  - 주차 분석 응답을 한 번에 반환. 비행편은 별도 `/v1/flights/status`로 유지
- `GET /v1/admin/backups`, `POST /v1/admin/backups`
  - 내부망 전제의 PostgreSQL custom-format 백업 목록/생성
- `GET /v1/admin/backups/{filename}`, `POST /v1/admin/backups/restore`
  - 백업 다운로드와 확인 후 복원
- `GET /v1/flights/status`
  - 선택 공항의 당일 출도착 비행편 마커
- `GET /v1/transport/highways/traffic`
  - PostgreSQL에 저장된 고속도로 소통 스냅샷
- `GET /v1/transport/highways/incidents`
  - PostgreSQL에 저장된 고속도로 돌발 스냅샷
- `GET /v1/transport/fuel/stations`
  - 최신 Playwright 오피넷 주유소·유가·편의정보
- `GET /v1/transport/statistics`
  - 저장 데이터 기반 고속도로 속도/돌발/유가 통계
- `GET /v1/transport/collector-status`
  - 통합 교통정보 scheduler와 소스별 수집 상태
- `GET /v1/transport/bus/terminals`
  - 3일 주기로 저장한 고속·시외버스 터미널 기준정보
- `GET /v1/transport/bus/timetable`
  - TAGO 시간표를 PostgreSQL 조회 조건별 snapshot으로 저장한다. 갱신 오류나 호출 보호 중에는
    기존 저장본과 갱신 상태를 반환한다. 시외버스는 한국 시간 당일만 제공한다.
  - 여객선과 함께 TTL·LRU 항목 상한을 둔 프로세스 cache를 사용해 장기 실행 중에도 무한히 쌓이지 않게 한다.

### 에러 응답 계약(problem+json)

원칙은 [ADR-005](../adr/005-versioned-rest-api-contract.md) 결정 2·5다. 아래는 2026-11-24 ADR-005에서 옮긴 세부다.

- **배경**: kor-travel-common 표준 `docs/standards/openapi.md` M3는 모든 4xx/5xx problem 본문에 확장 멤버
  `code`(UPPER_SNAKE)·`request_id`·`errors[]`를 두는 것을 생태계 표준으로 정했다(Transport는 Common task T-482,
  additive). 같은 날 Map 호출 감사(G1-F3·MC-01)는 `/v1/service/exports/*` 503이 사유를 한국어 `detail` 문장으로만
  실어 소비자가 수 시간짜리 stale과 수 초짜리 경합을 가르지 못한다고 지적했다.
- **형태**: RFC 7807 본문(`type`/`title`/`status`/`detail`/`instance`)과 한국어 `detail`은 그대로다. 기계 판독 사유가
  있는 응답에만 `code`(패턴 `^[A-Z][A-Z0-9_]*$`)를 더한다. 사유가 "잠시 뒤 다시"인 503은 HTTP `Retry-After: <정수 초>`를
  함께 준다.
- **구현**: `backend/app/core/problems.py`(`CodedHTTPException`, `problem_body`). `docs/openapi.json`의 `ProblemDetails`에
  필수 속성 `code`를 선언하고, 내부 export 경로의 503에 `Retry-After` 헤더를 선언한다.
- **`request_id`와 `errors[]`** (2026-12-25): backend가 만드는 모든 problem 본문에 있다. `request_id`는 응답 헤더
  `X-Request-ID`와 같다. `errors`는 검증 오류의 `{field, message}` 목록이고 다른 오류에서는 비어 있다. 검증 오류의
  `detail` 목록도 그대로 둔다. 응답이 나가는 한 곳(`backend/app/core/problem_fields.py`)에서 더한다.
  명세의 `ProblemDetails`도 두 필드를 필수로 적는다. 게이트웨이(nginx)가 만든 오류에는 두 필드가 없다.
- **다른 출처의 브라우저**: CORS가 `ETag`, `Retry-After`, `X-Request-ID`를 읽을 수 있게 노출한다.
- **공통 `code`** (2026-12-25): 고유한 사유가 없는 오류에는 상태별 공통 값이 들어간다(`COMMON_CODES`). 401 `UNAUTHORIZED`,
  403 `FORBIDDEN`, 404 `ROUTE_NOT_FOUND`, 405 `METHOD_NOT_ALLOWED`, 409 `CONFLICT`, 422 `VALIDATION_ERROR`, 429 `RATE_LIMITED`,
  500 `INTERNAL_ERROR`, 502 `BAD_GATEWAY`, 503 `SERVICE_UNAVAILABLE`, 504 `GATEWAY_TIMEOUT`, 그 밖은 `HTTP_ERROR`다. 없는 경로와
  토큰이 맞지 않는 요청은 같은 값이라 구별되지 않는다. 게이트웨이가 만드는 problem 본문에도 `code`가 있다.
- **인증 선언**: `docs/openapi.json`의 `TransportServiceToken`과 `TransportAdminToken`이다. 토큰이 맞지 않으면 401이 아니라
  404로 경로를 숨긴다.
- **고유한 `code`**: `/v1/service/exports/*` 503 등이 낸다. code 사전과 의미·`Retry-After` 힌트는
  [Map 인계 문서](../map-service-exports-handoff.md)와 [ADR-013](../adr/013-internal-service-exports-for-map.md)이 정본이다.
- **소비자 규칙**: `code`가 없거나, 모르는 값이거나, 공통 사전의 기본값(예: `SERVICE_UNAVAILABLE`)이면 상태 코드만의
  뜻으로 다룬다. 새 code 추가는 가산, 있는 code의 뜻 변경은 계약 변경이다.
- **프록시 `code`와 충돌 없음**: parking-radar 웹의 Next.js 프록시는 소문자 `code`(`backend_busy`·`backend_timeout`·
  `backend_unavailable`, `frontend/src/lib/full-history-proxy.ts`)를 낸다. 프록시가 만든 본문이고 값 공간(소문자 vs
  UPPER_SNAKE)이 겹치지 않으므로 건드리지 않았다.
- **남은 정렬(Common T-482)**: 모든 4xx/5xx의 기본 `code`(공통 S7.1 사전), `default` 응답 선언.

## 프론트 화면 구조

- 간결한 상단 헤더
- 공항 / 세부 주차장 / 새로고침 / 수동 수집 제어 영역
- 현재 주차 현황 표 또는 카드
- 최근 7일 시계열 차트
- 하루 흐름과 비행편 오버레이 차트
- 하루 흐름 오버레이 차트의 선택 공항 비행편 출도착 마커
- 요일 x 시간 평균 잔여 주차면 히트맵
- 요일 x 시간 평균 잔여 주차면 히트맵과 최고/최저 혼잡 시간 요약
- 요일별 임계 달성 시간 표
- 날짜별 임계 달성 시간 히스토리
- 스크롤 가능한 임계치 이벤트 목록
- 주차 요금 계산기

## 프론트 데이터 흐름

1. 초기 진입 시 `GET /v1/dashboard/bootstrap` 호출
2. 마지막으로 본 `공항 / 세부 주차장`을 localStorage와 cookie에서 복원
3. 현재 현황이 먼저 렌더링된 뒤 `GET /v1/dashboard/analytics`를 지연 호출
4. 비행편은 별도 요청으로 유지해 주차 화면을 막지 않는다.
5. 선택 공항 변경 시 설정을 1년 만료 cookie와 localStorage에 함께 저장한다.

기존 개별 분석 경로는 API 호환성을 위해 유지한다.

legacy 병렬 요청 경로:
   - `GET /v1/parking/current`
   - `GET /v1/parking/analytics/timeseries`
   - `GET /v1/parking/analytics/by-weekday-hour`
   - `GET /v1/parking/analytics/threshold-insights`
   - `GET /v1/parking/analytics/threshold-events`
   - `GET /v1/flights/status`
   - `GET /v1/admin/collector-status`
4. 세부 주차장 선택 시 같은 공항 코드에 `parking_lot_id`를 붙여 재호출

## 운영용 API 주소 처리

- 프론트는 `NEXT_PUBLIC_API_BASE_URL`이 설정되어 있으면 그 값을 사용한다.
- 값이 비어 있으면 같은 origin의 `/api/backend`를 호출한다.
- Next.js 서버는 `/api/backend/*` 라우트에서 허용된 백엔드 경로만 `BACKEND_INTERNAL_URL`로 프록시한다.
- JSON 응답은 최대 16 MiB와 본문 수신 기한 내에서 버퍼링한다. 본문 timeout은 RFC7807
  504, 크기 초과·수신 오류는 502로 반환한다. 백업 파일 등 비JSON 응답은 스트리밍하며,
  전송 시작 후 timeout은 상태 코드를 504로 바꾸지 않고 본문 읽기 실패로 처리한다.
- Docker/n150 운영값은 `BACKEND_INTERNAL_URL=http://127.0.0.1:14001`이다. 이는
  Manager의 Weather 정본과 동일한 host-network 계약이며, 개발의 bridge compose 기본값과
  혼동하지 않는다.
- 이 방식은 LAN IP와 `https://pr.digitie.mywire.org/` 외부 도메인을 같은 빌드로 처리하고, 외부 HTTPS 페이지가 HTTP API 포트를 직접 호출하는 문제를 피하기 위한 기본값이다.

## 관리자 설정(provider 키·로그인 기록)

소유자 결정(2026-12-17)에 따라 관리 화면에 설정 영역을 둔다. 공용 UI는 `@kor-travel/ui` `./settings`(common 1.5.0),
공용 Python 계약은 `kortravelcommon.settings`(common 1.7.0, 미배포)이며 그 전까지 같은 모양을 이 저장소에 둔다.

- API(모두 `/v1/admin/*` — 관리자 토큰 미들웨어가 먼저 닫는다. 토큰 미설정·32바이트 미만·불일치면 404):
  - `GET /v1/admin/settings`, `PATCH /v1/admin/settings` ← `{provider_keys: {이름: 새 값 또는 null}}`. 모양과 오류 코드는 공용
    `kortravelcommon.provider_keys.api`가 정한다. 빠진 이름과 빈 값은 그대로 두고 `null`은 저장한 값을 지운다. 하나라도 틀리면 아무것도
    바꾸지 않는다. `runtime_setting_audits`에는 이름만 남긴다. 행위자는 토큰이 맞은 요청의 `x-transport-admin-actor`다.
  - `GET /v1/admin/auth-events?limit=&before_id=` → `{items: [{id, at, type, outcome, username?, reason?, client?}],
    next_before_id}`(최신순). `POST /v1/admin/auth-events`는 관리 BFF의 login/logout route만 부른다(시각은 API가 정한다).
- 저장, 암호화, 다시 읽기는 공용 `kortravelcommon.provider_keys`가 한다(`app/services/provider_keys.py`는 키 목록, 감사 기록, 연결만 갖는다).
  암호화 키 목록 `TRANSPORT_CREDENTIAL_ENCRYPTION_KEY`는 API와 Dagster code-server가 같은 값을 받는다. 형식이 틀리면 기동하지 않는다.
  - 암호화 키가 없으면 저장은 503 `SECRET_KEY_MISSING`이고 지우기와 조회는 된다.
  - 저장한 값을 풀 수 없거나 한 번도 읽지 못했으면 환경 변수나 표본 자료로 대신하지 않고 그 키를 비운다.
  - 암호화 키 교체: 새 키를 맨 뒤에 더해 배포 → 맨 앞으로 옮겨 배포 → API 컨테이너에서 `python -m app.services.provider_keys rotate` →
    `rotate --check`가 `pending=0`이면 옛 키 제거. `status`는 이름마다 상태를 보인다(값은 출력하지 않는다).
- 실효 provider 키 = DB 값이 있으면 그 값, 없으면 env. 허용 목록은 `DATA_GO_KR_SERVICE_KEY`, `KEX_EX_API_KEY`,
  `KRIC_SERVICE_KEY`, `VWORLD_API_KEY`, `KAKAO_REST_API_KEY`, `OPENAI_API_KEY`다(`app/services/provider_keys.py`).
  모든 소비자가 `Settings` 필드를 호출 때 읽으므로 그 객체의 필드를 제자리에서 바꿔 적용한다.
  - API: 기동 때(서비스 생성 전), 30초마다, PATCH 직후 즉시. 공공데이터 키가 없다가 생기면(또는 반대) sample/실제 client를
    생성 때 고르는 서비스(주차 수집·비행편·공휴일)만 다시 만든다. 가림 목록(예외 로그·운영 콘솔)에 새 값을 더한다.
  - Dagster: op 시작 때 `_settings()`가 읽는다(같은 프로세스 30초 캐시, PostgreSQL만, 5초 상한). 주소 갱신 sensor·추천 메뉴
    schedule의 실행 판정도 같은 값을 본다. 다만 추천 메뉴 schedule 등록 자체는 코드 서버 기동 때 env 키 기준이다.
  - 읽기 실패는 마지막 값을 유지한다. 한 번도 읽지 못했거나 저장한 값을 풀 수 없으면 그 키는 비우고, 환경 설정이나 표본 자료로
    대신하지 않는다. 작업은 한 번도 읽지 못하면 실패한다.
- 관리 BFF `app/api/auth/login`·`logout`이 결과를 기록한다(공용 `admin-auth`). 기록 실패는 경고 로그만
  남기고 로그인·로그아웃 결과를 바꾸지 않는다. 비밀번호는 보내지 않는다.

## 관리 메뉴·설정 화면(공용 채택)

- 메뉴: `components/admin-shell.tsx`의 `transportMenuGroups`가 공용 `buildAdminMenu`(common AC-1)로 만든다. 순서는 홈 →
  도메인(교통·고속도로·유가·주차장·기차·버스·항공·여객선) → 수집 파이프라인 → 모니터링 → 앱 전용 링크 그룹 "교통 운영 도구"(common `extensionsLabel`) → 시스템(설정·API 점검)이다.
  운영 메뉴 조회 실패 안내 그룹은 시스템 앞에 둔다.
- rail: `railTone="brand"`(브랜드 자홍 hue 330의 어두운 면). rail 안에는 `kt-` 토큰만 쓰고, 조정은 `--kt-rail-*`로 한다.
  `app/admin-polish.css`의 rail 열 연장 배경도 같은 식을 쓴다. 하단은 `AdminIdentity`(`/api/admin/me` → `/v1/admin/me`)와 로그아웃이다.
- 설정 화면 `/settings`(`app/settings/`): 로그인 기록 `AuthEventTable`(최신순, 더 보기), 제공기관 키 상태(읽기 전용
  `SecretSettingsForm`), 제공기관 키 변경(`SecretSettingsForm`, `admin`만 편집 — API도 admin을 요구한다).
  BFF `/api/admin/{settings,auth-events,me}`는 `lib/admin-api.ts`가 로그인한 계정의 이름·권한과 관리자 토큰을 직접 싣는다.

## 관리 역할(viewer·operator·admin)

역할의 뜻과 헤더 해석은 공용 `kortravelcommon.admin_roles`를 쓴다. 위계는 `admin ⊇ operator ⊇ viewer`다.

- 계정: 관리 화면의 계정마다 권한(`admin`, `operator`)이 있다. 저장소는 `lib/session.ts`의 `adminAccounts()`이고, BFF의 `lib/auth.ts`가
  요청마다 계정의 이름과 권한을 읽는다. 읽지 못하면 503, 없거나 멈춘 계정은 401, 임시 비밀번호는 403이다. 계정 관리는
  [admin-password-rotation.md](../admin-password-rotation.md)에 있다.
- 전달: 관리 API 호출마다 `X-Kor-Travel-Transport-Roles`(관리자 토큰 `X-Kor-Travel-Transport-Admin-Proxy-Secret`, 행위자
  `X-Kor-Travel-Transport-Actor`·`-Actor-Name`과 같은 신뢰 경로). 옛 이름 `x-transport-admin-roles`·`-token`·`-actor`·`-actor-name`도
  받는다. BFF는 두 이름을 같은 값으로 보내고, 값이 다르면 토큰이 없을 때와 같은 404다(`backend/app/core/admin_headers.py`). API는 토큰이 맞은 요청에서만 이 헤더를 본다(토큰이 틀리면 지금처럼 404).
- 강제: API env `TRANSPORT_ADMIN_ROLES_REQUIRED`(운영 overlay `docker-compose.shared.yml`이 `true`). true면 헤더 누락도 403,
  false(개발·시험)면 누락을 `admin`으로 본다. 형식이 틀린 헤더는 늘 403(`code=ADMIN_ROLE_REQUIRED`)이다.
- 경로별 최소 역할(`required_role`, 첫 일치. 모르는 쓰기는 admin):

  | 요청 | 최소 역할 |
  | --- | --- |
  | 관리 GET 전체(`/v1/admin/*`, `/v1/transport/admin/*`, `/v1/ops/*`, `/v1/admin/me`) | viewer |
  | `GET /v1/admin/backups/{filename}`(DB 덤프 — provider 키 포함), `GET /v1/admin/auth-events` | admin |
  | `POST /v1/admin/collect`, `POST /v1/transport/admin/*`(좌표 보정·역 매핑) | operator |
  | `POST /v1/ops/actions`, `.../recover` | operator(강제 종료와 수집 시각 변경은 admin) |
  | `PATCH /v1/admin/settings`, `POST /v1/admin/backups`(오래된 백업을 지울 수 있다)·`/restore`, 그 밖의 쓰기 | admin |
  | `POST /v1/admin/auth-events`(로그인 전 BFF 시스템 기록) | 토큰만 |

- 운영 콘솔: `AdminPrincipal.roles`로 허용 동작을 줄인다. 그래서 `/v1/ops/capabilities`의 허용 동작도 역할을 따른다.
  `TRANSPORT_OPS_ACTION_GRANTS`가 있으면 그 역할 안에서 다시 줄인다.
- BFF가 Dagster에 직접 예약하는 주소 갱신 실행(`POST /api/address-refresh`)은 BFF가 operator 이상인지 확인한다.
- AdminIdentity 표시: `GET /v1/admin/me` → `{actor, roles}`.

## 운영상 주의할 점

- PostgreSQL 런타임 데이터는 공용 PostgreSQL(`127.0.0.1:11000`)의 `kor_travel_transport`에 있다. 쉬는
  `docker-compose.db.yml` 스택의 volume은 `kor-travel-transport_postgres_data`다(ADR-011).
- 백업 파일은 `./backups:/app/backups` bind mount로 별도 보존하며 git에 넣지 않는다.
- 실데이터 모드로 컨테이너를 띄울 때는 같은 환경 변수를 유지한 상태로 재기동해야 한다.
- 프론트 이미지를 새로 빌드한 뒤 컨테이너를 재생성하지 않으면 이전 UI가 계속 보일 수 있다.
- `client_mode=sample`이면 수집기 버튼과 시각 표시는 정상이어도 실데이터는 아니다.
