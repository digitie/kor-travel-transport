## 2026-12-31 — Fuel·EV·Parking Radar 로그인과 사용자 저장소를 Transport로 통합

- 세 웹과 Fuel Android가 공용 로그인 클라이언트를 쓴다. 웹은 동일 출처 BFF, 앱은 Fuel API로 연결한다. 게이트웨이는 같은 Transport API에서 세션을 검증하며 기존 지도별 서버 증명을 유지했다. 공항주차도 Google 세션을 확인한 뒤 주차 서버 증명을 사용한다.
- WSL에서 공용 소스와 격리 PG18, 모의 Google로 인증 흐름을 확인했다. 웹 빌드·Chromium 두 모드, 앱 타입 검사·모의 로그인, 게이트웨이 검사를 통과했다. 실제 Google 계정, 실기기, 운영 배포는 검증하지 않았다.
- Google 클라이언트와 DB는 공유하고 fuel-api·ev-api·pr-api 콜백을 분리했다. 공용 모듈과 직접 연계한 PG18 검사 53건과 nginx 격리 검사 114건이 통과했다.
- Fuel Android의 native-start·native-exchange POST를 기존 인증 프록시에 추가했다. 다른 메서드와 EV 경유, 잘못된 출처와 쿠키를 차단하고 JSON 본문 길이와 헤더 제거를 확인했다. native-exchange만 8192자 ID 토큰과 JSON에 맞춰 9 KiB까지 허용했다. 실제 Common과 격리 PG18의 네이티브 로그인 두 유지 설정도 통과했다.
- Common Python 1.20.0과 UI·tokens·toast 1.19.0을 고정했다. Fuel 앱 1.0.4(5)의 npm 버전을 동기화하고 Expo Android에서 KTGoogleSignInModule 한 개의 자동 연결을 확인했다.
- 운영 전 [로그인 전환 절차](runbooks/external-api-keys.md)에 따라 전용 DB와 세 콜백, pr-api 앞단 12311 연결과 앱 업데이트를 확인한다.
