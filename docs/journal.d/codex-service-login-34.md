## 2026-12-31 — Fuel·EV 로그인과 사용자 저장소를 Transport로 통합

- 두 웹과 Fuel Android가 공용 로그인 클라이언트를 쓴다. 웹은 동일 출처 BFF, 앱은 Fuel API로 연결한다. 게이트웨이는 같은 Transport API에서 세션을 검증하며 기존 지도별 서버 증명과 공항주차 웹은 유지했다.
- WSL에서 공용 소스와 격리 PG18, 모의 Google로 인증 흐름을 확인했다. 웹 빌드·Chromium 두 모드, 앱 타입 검사·모의 로그인, 게이트웨이 검사를 통과했다. 실제 Google 계정, 실기기, 운영 배포는 검증하지 않았다.
- 다음: Common 최종 핀과 잠금을 반영한 뒤 [로그인 전환 절차](runbooks/external-api-keys.md)에 따라 전용 DB와 콜백, 앱 업데이트를 확인한다.
