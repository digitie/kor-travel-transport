# Transport 외부 읽기 키와 기존 호출자 전환

이 변경은 Common의 `kortravelcommon.web.external_keys`가 포함된 버전과 함께 배포한다. Google 로그인은 #496과 통합했다. Common 핀, 로그인 제공자 연동, 기존 호출자의 인증 준비가 끝나기 전에는 배포하지 않는다. 아래의 호출자는 저장소의 코드와 Compose 기준이다. 운영 트래픽이나 사용자 수는 조사하지 않았다.

## 키 관리자와 호출 방법

- 관리 웹에서 관리자 계정으로 보안 메뉴의 **외부 API 키**를 연다(`/settings/api-keys`). 계정 확인 실패·조회자·운영자에게는 관리 메뉴와 목록 요청을 열지 않는다. 서버는 세션에서 만든 관리자 역할·계정·관리 토큰을 다시 요구한다. 쓰기는 같은 출처만 받는다.
- 서버용은 `X-KTT-API-Key` 헤더 한 곳에만 넣는다. 브라우저용은 허용 사이트를 등록한 후 HTTPS에서 `?key=`로 한 번만 보낸다. Common이 Origin/Referer를 대조한다. 사이트 확인은 브라우저 이용 범위를 제한하며 로그인 신원을 보증하지 않는다. 빈 값, 중복, 헤더와 쿼리 혼용, 서버 키의 쿼리 사용, 내부 인증 실패 후 외부 재시도는 허용하지 않는다.
- `backend/app/core/external_reads.py`의 `POLICY.paths`가 정본이다. 12301의 기존 노출 경로와 실제 API가 겹치는 25개 조회에 GET 및 같은 한도를 소비하는 HEAD만 허용한다. 12302 직결도 같은 정책이다. 외부 범위는 `public:read` 하나다. EV 전용 조회, 근처 유가 POST, 공항 대시보드, 요금 계산, 관리·내보내기·MCP는 외부 키로 열리지 않는다. IP나 listener 헤더만으로 신뢰하지 않는다.
- 관리 BFF `/api/admin/api-keys`는 API `/v1/admin/api-keys`로 GET 목록·POST 발급, `/{id}`로 PATCH 변경·DELETE 폐기, `/{id}/usage`로 GET 사용량만 중계한다. 원문은 발급 응답에서 한 번만 보인다. 만료·분/일 한도·사용 사이트 변경과 폐기를 관리하고, 429와 Retry-After를 확인한다. 감사 표에는 계정, 동작, ID, 시각만 쓴다. 관리자 화면은 최근 30일(KST)을 제공하고 90일 전보다 오래된 집계는 일별로 정리한다.
- 변경 트랜잭션 확정 뒤 같은 프로세스에서 목록을 다시 읽는다. 갱신 실패 시 마지막 승인 목록으로 요청을 받지 않고 복구 전까지 외부 조회를 닫는다. 다른 프로세스의 반영은 Common 주기 갱신에 의존한다(정상 DB에서 5초 목표, DB 장애 시 기존 목록의 최대 수명 60초). 사용량은 비동기 집계다. 한도는 프로세스별로 세고 목록 갱신 때 DB에서 합치므로 다중 워커에서는 갱신 사이에 초과할 수 있다.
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

## Parking Radar Google 로그인과 서버 간 인증

`docker-compose.shared.yml`의 `frontend`(12303)는 관리 웹의 `/parking`과 독립적이다. 배포 런북의 core 대상이며 GET / 상태 확인은 API 사용 가능 여부를 보증하지 않는다. `frontend/src/lib/api.ts:20,101-212`의 기본 호출은 같은 출처의 `/api/backend/v1`이다. 브라우저에서 backend로 직결하는 `NEXT_PUBLIC_API_BASE_URL` 재정의는 전환 전에 제거한다. 현 소스 기준 네 화면의 직접 호출은 아래 여섯 개다.

| 화면 | API 경로와 동작 | 호출 근거 |
| --- | --- | --- |
| 공통 및 `/` | GET `/v1/dashboard/bootstrap`으로 초기 및 공항 변경 자료. GET `/v1/admin/collector-status`로 수집 상태를 확인하고 바뀌었을 때 다시 읽음. 기본 15초, 창 활성화·다시 표시 포함 | `frontend/src/lib/dashboard-context.tsx:39,118,149,203-241` |
| `/analytics` | GET `/v1/dashboard/analytics`, GET `/v1/flights/status` | `frontend/src/hooks/use-analytics-data.ts:136,161` |
| `/history` | GET `/v1/parking/analytics/timeseries`로 기간·주차장별 시계열 | `frontend/src/components/pages/history-view.tsx:118-124` |
| `/fees` | POST `/v1/fees/calculate`로 요금 계산 | `frontend/src/components/pages/fees-view.tsx:45`, `frontend/src/lib/api.ts:206` |

주차 웹도 Google 로그인이 필수다. 로그인 전에는 화면 데이터와 요금 계산을 열지 않는다. pr 웹의 동일 출처 BFF는 `__Host-kt-parking` 쿠키만 골라 내부 `/map-auth/parking/check`가 204를 반환한 뒤 기존 주차 전용 서버 증명을 만든다. 이때 세션 쿠키와 증명을 같은 요청에 넣지 않는다. 외부 읽기 키나 다른 앱의 로그인은 주차 웹 세션을 대신할 수 없다. 웹의 상태 확인용 GET `/api/backend/health`에는 데이터도 증명도 없다.

- `frontend/src/proxy.ts`가 rewrite 전에 경로와 메서드를 확인한다. `/api/full-history` 직접 접근, `/api/backend/v1/parking/history`의 전체·페이지 이력, 일반 교통·지도·관리 경로는 공개하지 않는다. 화면 이력은 집계 시계열만 쓴다.
- `frontend/src/app/api/backend/[...path]/parking.server.ts`는 경로·메서드·조회 필드와 중복을 확인하고, 요금 계산은 허용한 출처의 JSON으로만 받고 실제 읽은 본문을 4 KiB로 제한한다. 요청의 인증·전달 헤더나 쿠키를 증명으로 쓰지 않는다. 고정된 내부 API로만 요청하며 리다이렉트는 따르지 않는다.
- 서버는 전용 원문에서 HMAC-SHA256으로 파생한 증명만 내부 헤더로 보낸다. API는 원문을 받지 않으며 메서드, 경로, 조회 필드와 증명을 독립적으로 확인한다. 파생값도 재사용 가능한 자격이다. 원문과 함께 로그, 명령행, 브라우저, URL, 이미지와 빌드 인자에 넣지 않는다. TLS가 끝나는 장비와 API의 디버그 헤더·쿼리 기록도 끈다.

### 운영 연결과 교체

1. Common 1.20.0 이상에서 계약과 실제 잠금 파일을 확인한다. 승인된 비밀 저장소에서 다른 용도로 쓴 적 없는 32바이트 이상의 난수로 만든 안전한 인쇄용 ASCII 값을 준비한다. `TRANSPORT_PARKING_WEB_TOKEN`으로 **frontend와 backend에만** 런타임 주입한다. 설정이 없으면 주차 화면의 데이터 요청은 닫힌다.
2. frontend의 `TRANSPORT_PARKING_WEB_ORIGINS`에 실제 공개 HTTPS origin을 경로와 끝 슬래시 없이 쉼표로 구분해 넣는다. 와일드카드·임의 전달 호스트는 허용하지 않는다. 설정이 없으면 요금 계산이 403이다. `NEXT_PUBLIC_API_BASE_URL`은 비운다. shared의 내부 목적지는 127.0.0.1의 API 포트, 일반 Compose는 backend:8000이다. 두 설정에서 공개 웹에 관리자·지도 토큰을 주지 않는다.
3. 교체 전에 후보 API와 웹을 한 쌍으로 검사한다. 구 API와 새 웹을 섞으면 구 API가 잘못된 자격도 받아들이므로 인증 검증을 대신할 수 없다. 구 웹도 서버 증명을 만들 수 있으므로 세션 검사를 포함한 새 웹과 API를 반드시 함께 전환한다. 양쪽이 준비된 뒤 함께 전환한다. 로그인 전 요청 차단과 로그인 후 네 화면·공항 전환·상태 갱신·요금 결과, 원본 이력 및 교통 조회 차단과 API 무인증 401을 모두 확인한다. `frontend/e2e/live-dashboard.spec.ts`의 주차 공개 화면·위조 증명 시험과 `full-history-encoding.spec.ts`를 사용한다. 관리자 모의 E2E나 첫 HTML만으로 판정하지 않는다.
4. 교체용 `TRANSPORT_PARKING_WEB_TOKEN_NEXT`는 backend만 읽는다. 새 값을 NEXT에 먼저 적용하고 웹의 현재 값을 바꾼 뒤 정상 조회와 요금을 확인한다. 마지막에 backend의 현재 값을 새 값으로 옮기고 NEXT를 비운다. 실패하면 두 값이 유효한 동안 웹을 전 값으로 돌린다. 유출된 값은 재사용하지 않는다. API의 현재·다음 키와 웹의 현재 키는 재생성 시 반영한다. 공용 Compose 변수의 동시 변경을 피하도록 단계별 적용 대상을 명시한다.

## 통합 및 복구

1. 환경별 현재 호출자와 앞단 로그 정책을 점검한다. 외부 호출자에게 키를 먼저 전달할 수 있도록 관리·저장소 준비와 조회 강제 전환을 분리하거나 격리된 후보에서 사전 발급한다. Common 핀·lock·카탈로그를 확인한다.
2. 사전 백업 후 Alembic `0078_external_keys`를 적용한다. `transport_keys`는 PUBLIC 권한을 제거한다. 기존 배포는 마이그레이션과 실행 DB 역할이 같다. 역할을 분리했다면 런타임에 스키마 USAGE, 키 표 SELECT·INSERT·UPDATE, 사용량·카운터 SELECT·INSERT·UPDATE·DELETE, audit INSERT만 부여하고 실제 역할로 시험한다.
3. EV·Fuel의 각 게이트웨이와 API의 서버 자격을 맞춘다. `TRANSPORT_EV_MAP_TOKEN`과 `TRANSPORT_FUEL_MAP_TOKEN`은 서로 다른 URL-safe 32자 이상의 전용 서버 비밀로 관리한다. API는 두 값과 교체용 `_NEXT`를 받고 게이트웨이는 자기 현재 값만 받는다. 교체는 API에 다음 값 등록 → 해당 gateway 교체 → API에서 이전 값 제거 순서다. 로그인 확인 서브요청이 정확히 204인 경우에만 `auth_request_set`을 통해 지도별 증명을 보내고, 게이트웨이에서 사용자가 보낸 증명과 앱 표지를 덮어쓴다. 로그인 확인 자체에는 지도 증명을 보내지 않는다. nginx의 location별 proxy_set_header 상속을 재검사한다. 204 이외의 2xx, 인증 장애, 빈 서버 증명은 데이터 upstream을 열지 않는다. 상태 확인과 CORS 사전 요청에는 로그인 검사를 적용하지 않으므로 /readyz 200만으로 지도 인증 준비를 판정하지 않는다.
4. API 직접 요청, 12301, 로그인 게이트웨이와 관리 세션, 기존 서비스·MCP를 분리해 검사한다. `scripts/probe-map-read-proof.py`는 네트워크 없는 로컬 nginx와 모의 응답으로 증명 주입과 세 콜백의 고정 헤더를 검증한다. 실제 Google 인증과 연결한 최종 시험은 별도다. 12303 전환과 키 준비가 끝나기 전에는 전환하지 않는다.
5. 실패하면 새 접근을 닫고 같은 스키마·권한 경계를 지원하는 검증된 조합으로 복구한다. 옛 API의 head 검사는 0077을 요구하고 익명 조회를 허용하므로 이전 이미지만 바로 되돌리지 않는다. 발급 이력이 한 건이라도 있으면 폐기된 키를 포함해 downgrade가 거절된다. 키·감사·한도 DB를 보존하고 문제 키의 폐기와 재발급을 우선한다.

## 로그인 통합 검증

Fuel·EV 웹은 같은 호스트의 BFF가 해당 앱의 쿠키만 골라 게이트웨이에 보낸다. Fuel Android의 직접 호출은 Bearer를 받는다. 두 경우 모두 게이트웨이의 내부 확인 경로가 같은 호스트의 Transport API(127.0.0.1:12302) `/map-auth/{client}/check`에 매 요청마다 확인한다. IP와 요청자가 넣은 앱 이름은 로그인 근거가 될 수 없다. 확인 요청에 데이터 쿼리·본문·지도 증명을 넣지 않고, 데이터 요청에는 쿠키, Bearer, 외부 키 헤더를 넣지 않는다. 12303에는 이 증명을 전달하지 않는다.

- `python scripts/probe-map-read-proof.py`는 로컬에 고정 nginx 이미지가 있는 상태에서 네트워크를 끄고 두 지도 앱의 204·200·206·401과 증명 유무, 세 콜백의 헤더 덮어쓰기와 pr-api의 다른 경로 차단을 확인한다.
- `python scripts/gateway-probe.py`는 12301·12302·12307·12309가 비어 있는 격리 환경에서 실행한다. 원본의 문법을 검사하고, 동작 시험용 사본은 수신과 로그인 확인 대상을 loopback으로 제한한다. Google 계정, 운영 호스트, 실제 키는 사용하지 않는다.
- 관리 frontend에서 `npm run build`를 먼저 마쳤다면 루트에서 `python scripts/gateway-probe.py --with-map-web`을 실행한다. 실제 Next 서버를 임시 loopback 포트로 띄워 세션 부재·위조 증명·로그인 성공·동일 쿠키 폐기 직후를 확인한다. 인증 확인 서버와 데이터 API는 합성 대역이다. Google 콜백·원래 주소 복귀·다중 탭 로그아웃은 별도 `e2e/map-session.spec.ts`에서 모의한다. 실제 제공자 계정 연동과 운영 키의 일치 여부는 이 시험으로 증명되지 않는다.

## Fuel·EV·Parking Radar 로그인 전환

Fuel·EV·Parking Radar 웹과 Fuel Android는 Transport API 한 곳에서 Google OAuth client_id 하나와 전용 사용자 DB `fuel_ev_auth`를 공유한다. 앱별 쿠키와 세션, Google에 전달하는 콜백 주소는 분리한다. 한 클라이언트에 아래 세 HTTPS 주소를 모두 등록한다.

| 웹 또는 앱 | 등록할 Google 콜백 | 게이트웨이 포트 | X-KT-Login-Callback |
| --- | --- | --- | --- |
| Fuel 웹·Android | `https://fuel-api.digitie.mywire.org/auth/oauth/google/callback` | 12307 | fuel |
| EV 웹 | `https://ev-api.digitie.mywire.org/auth/oauth/google/callback` | 12309 | ev |
| Parking Radar 웹 | `https://pr-api.digitie.mywire.org/auth/oauth/google/callback` | 12311 | parking |

각 게이트웨이는 콜백 GET의 질의만 보존하고 외부 헤더와 본문을 버린 뒤 위 값을 고정한다. Common은 이 헤더가 하나이며 state의 클라이언트와 일치할 때만 교환한다. fuel-android의 콜백은 fuel이다. pr-api는 콜백 이외의 모든 경로를 404로 거부한다. 공용 API 키와 서버 간 내보내기는 12301의 별도 정책을 따른다.

1. Common 핀을 반영할 때 백엔드에 `kor-travel-common[service-login]` 추가 기능을 포함해 잠금을 갱신한다. 웹과 Fuel 앱에 `@kor-travel/ui/login-client`를 제공하는 같은 UI 패키지를 설치한다. 웹은 `@kor-travel/ui/login`도 사용한다.
2. 별도 승인된 DB 준비 단계에서 Common의 `kortravelcommon/service_login/sql` 디렉터리에서 소유자 권한으로 `psql -X -d postgres -v auth_store=fuel_ev_auth -f provision.sql`을 실행한다. 이 파일이 schema.sql도 적용한다. 전용 역할의 암호는 별도로 설정한다. 앱 데이터 DB, Forest와 PinVi의 역할·사용자·세션은 공유하지 않는다.
3. backend 컨테이너에만 `TRANSPORT_MAP_AUTH_DATABASE_URL`(postgresql+asyncpg, 사용자와 DB 모두 fuel_ev_auth), `TRANSPORT_MAP_AUTH_GOOGLE_CLIENT_ID`, `TRANSPORT_MAP_AUTH_GOOGLE_CLIENT_SECRET`, `TRANSPORT_MAP_AUTH_PKCE_SECRET`(독립 난수 32자 이상)을 주입한다. `TRANSPORT_MAP_AUTH_DOMAIN` 기본값은 digitie.mywire.org이다. 다른 서비스와 환경 파일을 공유하지 않는다. ASGI 종료 시 공용 모듈이 로그인 풀을 닫는다.
4. 웹의 동일 출처 BFF에서 각 앱의 `/map-auth/{client}/` 아래 start·exchange·session·logout을 내부 API로 보낸다. pr 웹은 `https://pr.digitie.mywire.org`와 parking을 사용한다. 웹 세션 검사 check는 서버 전용이다. 지도 데이터는 Fuel 12307, EV 12309를 거친다. Fuel 수동 갱신과 주차 데이터 BFF는 로컬 세션을 확인한 뒤 각각 기존 내부 증명만 사용한다.
5. 전환 전에 실제 HAProxy의 pr-api 대상과 12311 사용 여부를 확인한다. Odroid shared의 12302는 Uvicorn이며 원격 지표 수집도 처리한다. 웹 12303과 게이트웨이는 로그인 경로에 loopback으로만 접근한다. 별도 승인된 전환에서 transport-api-gateway의 12311 리스너로 pr-api를 연결한다. 12302와 옛 14001을 공개 로그인 대상으로 쓰지 않는다. 헬스 체크는 12311의 TCP 연결과 내부 API readyz를 사용한다. 앞단에서 사용자별 요청 빈도를 제한하고 쿼리·본문·쿠키·Authorization·Location은 기록하지 않는다. Uvicorn 접근 로그는 전체 API에서 끈다. Fuel 게이트웨이만 `/map-auth/fuel-android/`의 session GET 및 start·exchange·native-start·native-exchange·logout POST를 연다. native-exchange만 ID 토큰과 nonce를 위해 9 KiB를 허용하며 나머지 앱 인증 요청은 2 KiB로 제한한다. 앱 복귀 주소는 `digitie-fuel://oauth`이다.
6. API, 게이트웨이, 웹, 앱을 함께 전환한다. 기존 로그인 저장소의 세션은 새 DB에서 유효하지 않아 재로그인이 필요하다. 이전 앱은 업데이트가 필요하다. 웹별 __Host-kt-fuel·__Host-kt-ev·__Host-kt-parking 쿠키와 Android Bearer를 구분하고 유지 선택 시 30일, 해제 시 최대 12시간과 재시작 여부를 확인한다. 로그아웃 직후 조회 거절, 다른 앱 세션 유지, 인증 설정 누락 시 503 및 일반 상태 경로 정상 동작을 확인한다. 장애 시 연동 서비스 버전을 함께 되돌리고 인증 우회 경로는 열지 않는다.
