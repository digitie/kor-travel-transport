## 2026-12-18 — [향후] 컨테이너 베이스 이미지 common T-510 권장안 통일 계획

- common #271이 컨테이너 베이스 이미지 권장안(강제 아님)과 조사 task T-510을 추가했다. transport 몫을 백로그 `CONTAINER-BASE-T510`으로 기록했다.
- 범위: backend의 미사용으로 보이는 GDAL 컴파일 제거 확인, builder/runtime 분리·non-root, Playwright chromium 분리 여부, 권장 slim digest 정렬, frontend·admin trixie-slim, gateway digest 병기.
- 이번 PR은 문서만 바꾼다. Dockerfile은 바꾸지 않았다.
- 다음: 착수 시 backend GDAL 사용 여부를 먼저 확인하고 제거한다.
