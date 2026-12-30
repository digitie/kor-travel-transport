# Transport 외부 읽기 키와 기존 호출자 전환

이 변경은 Common의 `kortravelcommon.web.external_keys`가 포함된 버전과 함께 배포한다. Common 핀과 Google 로그인 작업을 합치기 전에는 단독 배포하지 않는다. 아래의 호출자는 저장소의 코드와 Compose 기준이다. 운영 트래픽이나 사용자 수는 조사하지 않았다.

## 키 관리자와 호출 방법

- 관리 웹에서 관리자 계정으로 보안 메뉴의 **외부 API 키**를 연다(`/settings/api-keys`). 계정 확인 실패·조회자·운영자에게는 관리 메뉴와 목록 요청을 열지 않는다. 서버는 세션에서 만든 관리자 역할·계정·관리 토큰을 다시 요구한다. 쓰기는 같은 출처만 받는다.
- 서버용은 `X-KTT-API-Key` 헤더 한 곳에만 넣는다. 브라우저용은 허용 사이트를 등록한 후 HTTPS에서 `?key=`로 한 번만 보낸다. Common이 Origin/Referer를 대조한다. 사이트 확인은 브라우저 이용 범위를 제한하며 로그인 신원을 보증하지 않는다. 빈 값, 중복, 헤더와 쿼리 혼용, 서버 키의 쿼리 사용, 내부 인증 실패 후 외부 재시도는 허용하지 않는다.
- `backend/app/core/external_reads.py`의 `POLICY.paths`가 정본이다. 12301의 기존 노출 경로와 실제 API가 겹치는 25개 조회에 GET 및 같은 한도를 소비하는 HEAD만 허용한다. 12302 직결도 같은 정책이다. 외부 범위는 `public:read` 하나다. EV 전용 조회, 근처 유가 POST, 공항 대시보드, 요금 계산, 관리·내보내기·MCP는 외부 키로 열리지 않는다. IP나 listener 헤더만으로 신뢰하지 않는다.
- 관리 BFF `/api/admin/api-keys`는 API `/v1/admin/api-keys`로 GET 목록·POST 발급, `/{id}`로 PATCH 변경·DELETE 폐기, `/{id}/usage`로 GET 사용량만 중계한다. 원문은 발급 응답에서 한 번만 보인다. 만료·분/일 한도·사용 사이트 변경과 폐기를 관리하고, 429와 Retry-After를 확인한다. 감사 표에는 계정, 동작, ID, 시각만 쓴다. 관리자 화면은 최근 30일(KST)을 제공하고 90일 전보다 오래된 집계는 일별로 정리한다.
- 변경 트랜잭션 확정 뒤 같은 프로세스에서 목록을 다시 읽는다. 갱신 실패 시 마지막 승인 목록으로 요청을 받지 않고 복구 전까지 외부 조회를 닫는다. 다른 프로세스의 반영은 Common 주기 갱신에 의존한다(정상 DB에서 5초 목표, DB 장애 시 기존 목록의 최대 수명 60초). 사용량은 비동기 집계다. 한도는 프로세스별 계수이므로 다중 워커 확대 전 합산 정책을 확인한다.
- 관리·외부 응답의 저장을 막고, 조회 쿼리에서 인증 값을 제거한다. 12301·12307의 시간 로그는 경로만 남기고 nginx의 요청 줄 포함 경고를 끈다. backend 접근 로그도 쿼리를 뺀다. 앞단 HAProxy와 관측 도구에서도 원문 URL, 헤더, 응답 본문, 렌더링한 nginx 설정을 수집하지 않는지 확인하기 전에는 브라우저 키를 발급하지 않는다.

## 기존 호출자

| 호출자 | 유지할 경계 |
| --- | --- |
| 관리 웹 12305 | 로그인 BFF가 허용된 조회와 요금 계산에만 기존 관리 토큰에서 분리한 HMAC 증명(`transport-admin-read-v1`)을 보낸다. 지도 입장 제한용 `places-admin-lane`과 분리한다. 기존 관리 쓰기·운영 콘솔 권한과 별개다. |
| Map 및 PinVi의 내보내기·상세 API | `/v1/service/exports/*`·기존 서비스 경로는 종전 서비스 토큰과 기존 접속 경계를 보존한다. Map 색인, PinVi 공항·주차 및 열차·가격 상세 호출을 외부 키로 대체하지 않는다. |
| Fuel MCP | 12301 `/mcp`의 전용 허용 목록과 기존 MCP 인증을 유지한다. 웹의 API 키로 대체하지 않는다. |
| Fuel 웹·Android와 EV 웹 | 각자 로그인한 앱 → 전용 gateway(12307·12309) → API. Fuel은 주유소 한정 places, 통계·가격·지역·근처 조회까지, EV는 충전소·지도·검색만 허용한다. Fuel의 수동 갱신은 기존 전용 내부 토큰을 유지한다. |
| 일반 12301 조회·외부 자동화 | 무인증 호출을 조사하고 전환 전에 용도별 외부 키를 발급한다. URL에 서버용 키를 넣지 않는다. |
| 수집 확인·성능 진단 | `verify-dagster-workers-server14.py`, `observe-read-baseline.py`, `benchmark-db-reads.py`는 전용 검증 환경에서 이미 준비한 `TRANSPORT_ADMIN_READ_PROOF`로 12302 loopback에만 조회한다. 리다이렉트에 증명을 넘기지 않는다. 쓰기 토큰을 명령행으로 전달하지 않는다. 합성 `benchmark-read-performance.py`는 시험용 증명만 쓴다. |

## parking-radar의 범위와 무중단 전환 조건

`docker-compose.shared.yml`의 `frontend`(12303)는 관리 웹의 `/parking`과 독립적이다. 배포 런북의 core 대상이며 GET / 상태 확인은 API 사용 가능 여부를 보증하지 않는다. `frontend/src/lib/api.ts:20,101-212`의 기본 호출은 같은 출처의 `/api/backend/v1`이다. 브라우저에서 backend로 직결하는 `NEXT_PUBLIC_API_BASE_URL` 재정의는 전환 전에 제거한다. 현 소스 기준 네 화면의 직접 호출은 아래 여섯 개다.

| 화면 | API 경로와 동작 | 호출 근거 |
| --- | --- | --- |
| 공통 및 `/` | GET `/v1/dashboard/bootstrap`으로 초기 및 공항 변경 자료. GET `/v1/admin/collector-status`로 수집 상태를 확인하고 바뀌었을 때 다시 읽음. 기본 15초, 창 활성화·다시 표시 포함 | `frontend/src/lib/dashboard-context.tsx:39,118,149,203-241` |
| `/analytics` | GET `/v1/dashboard/analytics`, GET `/v1/flights/status` | `frontend/src/hooks/use-analytics-data.ts:136,161` |
| `/history` | GET `/v1/parking/analytics/timeseries`로 기간·주차장별 시계열 | `frontend/src/components/pages/history-view.tsx:118-124` |
| `/fees` | POST `/v1/fees/calculate`로 요금 계산 | `frontend/src/components/pages/fees-view.tsx:45`, `frontend/src/lib/api.ts:206` |

별도 호환 경로도 남아 있다. `frontend/next.config.ts:33-35`는 limit 없는 GET `/api/backend/v1/parking/history`를 `/api/full-history`로 바꾼다. `src/pages/api/full-history.ts:36-48`의 직접 진입과 App Router의 대체 분기를 함께 보호해야 한다. 공항 목록·현재 주차·공휴일·단일 분석 API는 클라이언트 함수가 있어도 이 네 화면에서 직접 부르는 근거가 없다. `src/app/api/backend/[...path]/route.ts:23-56,78-92,264-275`의 기존 프록시 허용 범위에는 훨씬 넓은 `transport/*` 등도 포함된다. 이 프록시는 세션을 검증하지 않고 accept·content-type과 공개 listener 표지만 전달한다. 이 상태에서 일괄적으로 서비스 토큰을 추가하면 모든 익명 사용자가 조회 권한을 얻는다.

**출시 차단 조건** — 이 브랜치 단독 적용 시 12303의 무인증 초기 조회는 401이다. 기존 인증된 관리 웹 `/parking`은 별도 BFF로 유지된다. 12303 사용을 계속하려면 아래 전환을 먼저 완료한다.

1. 기존 화면 URL을 유지하고, 앞단에서 검증한 사용자 세션을 12303 서버도 요청마다 검증한다. 직접 포트·대체 URL에서도 같은 검사를 거친다. 쿠키 없는 요청, 만료, 검증 장애, 위조 인증 헤더에는 backend 증명을 발급하지 않는다. 익명 공개 유지가 필요하면 공개 범위를 별도로 승인받을 때까지 기존 배포를 유지한다.
2. 전용 서버 자격과 위 여섯 경로의 메서드별 정확한 허용 목록을 API와 두 프록시에 함께 적용한다. 관리자 증명 재사용, 브라우저에 서버 키 삽입, 전체 경로 포워딩을 금지한다. POST는 같은 출처·JSON·본문 상한을 확인한다. 원본 이력은 실제 소비자 확인 후 필요한 경우에만 별도 권한으로 추가하고 gzip·ETag를 보존한다.
3. 새 인증과 BFF를 먼저 격리 환경에서 연결한다. 새 API로 전환하기 전에 로그인한 네 화면의 첫 로드, 공항 전환, 수집 상태 갱신, 만료·재로그인, 시계열, 요금 계산, 이력 직접 경로와 권한 외 경로 차단을 확인한다. 관리자 E2E `e2e/parking-admin.spec.ts:289-299`는 응답을 모의하므로 이 확인을 대신할 수 없다. `backend/tests/test_external_keys.py`는 실제 PG에서 현재 인증 경계를 검증한다.

## 통합 및 복구

1. 환경별 현재 호출자와 앞단 로그 정책을 점검한다. 외부 호출자에게 키를 먼저 전달할 수 있도록 관리·저장소 준비와 조회 강제 전환을 분리하거나 격리된 후보에서 사전 발급한다. Common 핀·lock·카탈로그를 확인한다.
2. 사전 백업 후 Alembic `0078_external_keys`를 적용한다. `transport_keys`는 PUBLIC 권한을 제거한다. 기존 배포는 마이그레이션과 실행 DB 역할이 같다. 역할을 분리했다면 런타임에 스키마 USAGE, 키 표 SELECT·INSERT·UPDATE, 사용량·카운터 SELECT·INSERT·UPDATE·DELETE, audit INSERT만 부여하고 실제 역할로 시험한다.
3. 로그인 담당과 EV·Fuel 게이트웨이를 함께 맞춘다. `TRANSPORT_EV_MAP_TOKEN`과 `TRANSPORT_FUEL_MAP_TOKEN`은 서로 다른 URL-safe 32자 이상의 전용 서버 비밀로 관리한다. API는 두 값과 교체용 `_NEXT`를 받고 게이트웨이는 자기 현재 값만 받는다. 교체는 API에 다음 값 등록 → 해당 gateway 교체 → API에서 이전 값 제거 순서다. 로그인 확인 서브요청이 정확히 204인 경우에만 `auth_request_set`을 통해 지도별 증명을 보내고, 게이트웨이에서 사용자가 보낸 증명과 앱 표지를 덮어쓴다. 로그인 확인 자체에는 지도 증명을 보내지 않는다. nginx의 location별 proxy_set_header 상속을 재검사한다. 현재 단독 템플릿은 로그인 확인이 없어 증명을 비운다.
4. API 직접 요청, 12301, 로그인 게이트웨이와 관리 세션, 기존 서비스·MCP를 분리해 검사한다. `scripts/probe-map-read-proof.py`는 네트워크 없는 로컬 nginx와 모의 응답으로 증명 주입만 검증한다. 실제 Google 인증과 연결한 최종 시험은 별도다. 12303 전환과 키 준비가 끝나기 전에는 전환하지 않는다.
5. 실패하면 새 접근을 닫고 같은 스키마·권한 경계를 지원하는 검증된 조합으로 복구한다. 옛 API의 head 검사는 0077을 요구하고 익명 조회를 허용하므로 이전 이미지만 바로 되돌리지 않는다. 발급 이력이 한 건이라도 있으면 폐기된 키를 포함해 downgrade가 거절된다. 키·감사·한도 DB를 보존하고 문제 키의 폐기와 재발급을 우선한다.
