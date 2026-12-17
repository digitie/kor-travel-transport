## 2026-12-18 — 관리자 설정·역할 마무리(common 1.5.0·1.7.0 정식본, 적대적 리뷰)

- Common UI·tokens·toast 1.5.0 정식 제작본으로 교체했다. 제작 `ddee2322`, 카탈로그·정책 `36d305bf`, CI run 50096754889이다. Python은 `py-v1.7.0`으로 고정했다. 역할·설정 사본은 지우고 `kortravelcommon.admin_roles`·`kortravelcommon.settings`를 import한다. 감사 기록은 `redact_secrets`를 거친다.
- 적대적 리뷰 두 건을 받았다. James는 프런트·live UI, Popper는 백엔드·DB·운영을 맡았다. 두 리뷰 모두 P0는 없었다. 반영한 내용은 다음과 같다.
  - P1: 관리 웹 배포 스크립트 preflight가 역할 헤더(`viewer`)를 싣는다. 로그인 실패 기록은 프로세스마다 1분에 20건(시도 초과는 1건)으로 제한한다. 로그인 기록은 보존 기간이 지나면 기록 시점에 지운다(`ADMIN_AUTH_EVENT_RETENTION_DAYS` 기본 365일, `ix_admin_auth_events_at`). Dagster log forwarder는 DB 키를 먼저 적용한 뒤 가림 목록을 만든다. 모바일 메뉴·운영 진단 e2e의 항목 수와 순서를 갱신했다.
  - P2: 실패 기록에는 설정된 관리자 이름과 같을 때만 아이디를 남긴다(아이디 칸에 비밀번호를 넣은 경우 보호). 교체로 물러난 키도 계속 가린다. 고속도로·유가 서비스는 키가 바뀌면 다시 만들고, 옛 서비스는 120초 뒤 닫는다. 주기 확인과 PATCH 직후 확인은 lock으로 순서를 맞춘다. 한글 행위자 이름은 퍼센트 인코딩해 전달한다. 설정 화면에 불러오는 중·오류·역할 설정 오류(403) 상태를 더하고, 더 보기는 커서로 이어 붙이며, 사유는 한국어로 보인다. 조회 역할에는 읽기 전용 상태 하나만 보인다. `TRANSPORT_ADMIN_ROLES_REQUIRED`는 compose에서 기본 `true`이고 운영 overlay에서 끌 수 있다.
  - 남긴 판단(P2): 로그인·로그아웃 응답은 기록을 최대 2초 기다린다. Next `after()`는 route 단위 시험에서 요청 범위가 없어 쓰지 않았다. Settings 기본값 `transport_admin_roles_required=False`는 시험·로컬 단독 실행 호환용이며 compose 경로는 모두 true다. DB에 저장한 provider 키는 평문이라 백업에 들어간다. 그래서 백업 내려받기는 admin만 할 수 있고, 복원하면 키와 감사·로그인 기록도 백업 시점으로 돌아간다. Dagster op 시작은 DB 읽기에 최대 10초 더 걸릴 수 있다. 조회 역할도 키 끝 4자 hint를 본다(공용 계약).
- 다음: 소유자 결정 두 가지를 기다린다. (a) provider 키 저장 암호화(Weather는 Fernet `weather_provider_credentials`), (b) 로그인 기록 보존 기간(지금 기본 365일). 결정이 나면 반영한 뒤 머지한다.
