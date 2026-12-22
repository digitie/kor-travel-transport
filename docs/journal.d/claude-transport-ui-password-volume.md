## 2026-12-22 — 관리자 비밀번호 저장소를 정식 배포 구성에 포함

- 소유자 결정에 따라 화면에서 비밀번호를 바꾸는 기능을 운영에서 켠다. `docker-compose.transport-admin.yml`이 전용 볼륨을 늘 연결하고 `TRANSPORT_UI_PASSWORD_DB`를 값 없이 선언한다. `.env.prod`에 줄이 없는 동안에는 지금과 같이 로그인한다.
- 선택 override로 두면 다음 배포에서 볼륨과 경로가 빠져 폐기한 비밀번호가 다시 통한다. `scripts/deploy-transport-admin-prod.sh`는 켠 뒤 Manager 관문(`ktdctl ui-password gate transport`)을 통과해야 컨테이너를 바꾼다.
- 켠 서버에서는 서버 파일을 바꾸기 전에도 저장소를 본다. 관문이 없던 커밋의 스크립트는 Manager가 `service-release verify` 단계에서 멈춘다.
- 비밀번호를 바꾸면 Actions secret `TRANSPORT_ADMIN_E2E_PASSWORD`도 바꿔야 한다. 안내 문구를 "지금 로그인 비밀번호"로 고쳤다. secret은 바꾸지 않았다.
- 다음: Manager #753을 설치하고 이 변경을 배포한 뒤, Manager `docs/ui-password.md` 순서대로 odroid에서 켠다.
