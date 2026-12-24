# Transport 관리 UI 계정과 비밀번호

## 계정과 권한

- `설정 > 비밀번호·키`에서 관리자가 계정을 더하고, 권한을 바꾸고, 사용을 중지한다. 저장소가 켜져 있어야 한다.
- 권한은 두 가지다. 관리자(`admin`)는 모든 화면을, 운영자(`operator`)는 조회, 수집과 작업 실행, 좌표와 역 매핑 보정을 쓴다. 수동으로 이은 역을 여러 개 한 번에 바꾸거나 지우는 것은 관리자만 한다.
  계정, 키, 수집 시각 변경, 강제 종료, 백업, 로그인 기록은 관리자만 한다. 경로별 권한은 `backend/app/core/admin_roles.py`가 정한다.
- 새 계정은 임시 비밀번호로 로그인해 `/password`에서 새 비밀번호를 정한다. 그 전에는 다른 화면과 API가 열리지 않는다.
- 권한 변경과 사용 중지는 다음 요청부터 적용된다. 첫 계정(`TRANSPORT_UI_USER`)은 멈출 수 없다.
- 누구나 자기 비밀번호를 바꾼다.
- 관리 API는 요청한 계정의 이름을 받는다. 쓰기 요청의 이름은 거절된 것까지 요청 로그(7일 보관), 운영 동작은 동작 원장, 키 변경은 키 목록에 남는다. 동작 기록은 관리자가 모든 계정의 것을, 운영자가 자기 것만 본다.
- 이 기능이 없는 이전 이미지로 돌아가면 첫 계정만 로그인된다. 더한 계정은 저장소에 남는다.

`TRANSPORT_UI_PASSWORD_DB`를 생략하면 `TRANSPORT_UI_PASSWORD`의 계정 하나로 동작한다. 조회는 200과 `state: "unconfigured"`, 교체는 503이다.
빈 값도 설정으로 간주한다. 활성화한 뒤에는 파일 누락, 권한 오류, 계정 불일치 시 로그인을 거부한다.

## 최초 준비

- `TRANSPORT_UI_PASSWORD`에 `pbkdf2_sha256$반복수$salt$hash` 해시를 사용한다. salt와 32바이트 해시의 인코딩은 패딩 없는 Base64URL이다.
- `TRANSPORT_UI_SESSION_SECRET`에는 독립적인 무작위 비밀을 유지한다. 계정은 `TRANSPORT_UI_USER`의 앞뒤 공백을 제거한 값이며 기본값은 admin이다.
- 프록시가 외부 Host와 전달 헤더를 검증하고 덮어써야 한다. POST에는 허용된 Origin이 필수다.

원문 비밀번호는 받지 않는다. `TRANSPORT_UI_PASSWORD`에 원문이 있으면 로그인은 503이다.
주소마다 로그인을 제한하려면 앞단 프록시가 쓴 X-Forwarded-For와 그 단 수(`TRANSPORT_UI_TRUSTED_PROXY_HOPS`, 비었으면 옛 `TRANSPORT_UI_TRUST_PROXY`)가 필요하다. 아니면 전체를 묶어 1분에 20회로 제한한다. 공개 fuel 모드에는 이 저장소를 연결하지 않는다.

## 운영에서 켜기

운영 서버에서는 Manager 명령이 해시 전환, 볼륨, 저장소 초기화, 확인을 함께 한다. 순서와 되돌리기는
`kor-travel-docker-manager`의 `docs/ui-password.md`가 정본이다.

```sh
sudo ktdctl ui-password prepare transport --confirm   # 현재 비밀번호의 해시, 볼륨, 저장소. 다시 돌려도 안전하다.
sudo ktdctl ui-password enable transport --confirm    # .env.prod에 TRANSPORT_UI_PASSWORD_DB를 넣고 켠 것으로 기록한다.
```

- `docker-compose.transport-admin.yml`이 볼륨 `kor-travel-transport-ui-auth`를 `/var/lib/kor-travel/transport-ui`에 늘 연결한다.
  저장소는 그 아래 `auth/password.sqlite`다. 전용 디렉터리는 node 소유 0700, 파일은 0600이다.
- `TRANSPORT_UI_PASSWORD_DB`는 값 없는 선언이라 `.env.prod`에 줄이 없으면 컨테이너에도 없다(꺼짐).
- 켠 뒤 `scripts/deploy-transport-admin-prod.sh`는 컨테이너를 바꾸기 전에 `ktdctl ui-password gate transport`를 통과해야 한다.
  저장소, 볼륨, 계정이 없거나 새 이미지에 이 기능이 없으면 멈춘다. 같은 것을 서버 파일을 바꾸기 전에 지금 이미지로 먼저 본다.
- **켠 뒤에는 이 관문이 들어오기 전의 커밋을 배포하지 않는다.** 그 compose에는 볼륨과 경로가 없어 처음 비밀번호가 다시 통한다. Manager는 켠
  서버에서 관문을 부르지 않는 스크립트를 `service-release verify transport` 단계에서 멈춘다. 켜기 전으로 돌아가야 하면 버전 0일 때만
  `ktdctl ui-password disable transport`를 하고 관리 웹을 다시 만든 뒤에 배포한다. 버전이 1 이상이면 돌아가지 않는다.
- 다른 서비스와 공유하거나 네트워크 파일시스템에 두지 않는다. `docker compose down -v`로 볼륨을 지우지 않는다.

## 검증과 복구

로그인 후 `GET /api/auth/password`의 버전 0을 확인한다. 같은 경로에 JSON으로
`current_password`, `new_password`, `expected_version`을 POST한다.
10분 동안 처리 중이거나 거부된 시도 5건부터 429가 적용된다. 로그인 제한은 별도다.
바꾼 기기는 새 세션을 받고 다른 기기의 로그인은 끝난다. 버전 1과 새 로그인 성공, 이전 비밀번호 거부를 확인한 다음
`sudo ktdctl ui-password retire-initial transport --confirm`으로 초기 해시를 폐기하고 한 번 더 재생성한다.
`TRANSPORT_UI_PASSWORD`를 비우면 compose가 멈추므로 지우지 않는다.
재시작 후에도 같은 계정, 마운트, DB 경로와 새 로그인을 확인한다.

**비밀번호를 바꾸면 GitHub Actions secret `TRANSPORT_ADMIN_E2E_PASSWORD`도 바꾼다.** 배포한 관리 화면을 시험하는 `Transport admin live E2E`가 이 값으로
로그인한다. 언제나 지금 로그인되는 비밀번호여야 하고, `.env.prod`의 `TRANSPORT_UI_PASSWORD`(처음 해시나 폐기한 값)를 넣지 않는다.
저장소 Settings > Secrets and variables > Actions에서 바꾸거나 `gh secret set TRANSPORT_ADMIN_E2E_PASSWORD`를 실행해 물어볼 때 입력한다. 값을 명령
인자로 주지 않는다. 바꾼 뒤 시험을 한 번 돌린다. 옛 비밀번호가 남은 env 사본과 백업의 정리는 Manager `docs/ui-password.md` §3.7에 있다.

DB에는 해시와 감사 기록이 있다. 백업과 복원은 `ktdctl ui-password backup`, `restore`로 한다. 이전 백업은 당시 비밀번호를 다시 활성화할 수 있다.
쓸 백업이 없거나 비밀번호를 잊었으면 `ktdctl ui-password reset transport --confirm`으로 새로 정한다. 경로 해제로 복구하지 않는다.
