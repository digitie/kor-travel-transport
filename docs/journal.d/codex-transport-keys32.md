## 2026-12-30 — 외부 읽기 키와 관리·지도 서비스 인증 분리

- PostgreSQL 0078과 공용 키 저장소·화면을 연결하고, 외부 GET·HEAD 목록과 관리자·EV·Fuel 읽기 증명을 분리했다.
- WSL 격리 PG에서 API·인증 시험, 관리자 Vitest, TypeScript와 격리 nginx 로그인 응답 모의 시험을 실행했다. 실제 로그인·배포는 진행하지 않았다.
- parking-radar 네 화면이 쓰는 GET 5개와 POST 1개, 원본 이력 프록시를 구분했다. 위젯을 오프라인 빌드한 뒤 Fuel MCP·OpenAPI 회귀 20건과 모의 지도 게이트웨이 8건이 통과했다.
- 다음: Common 핀과 Google 로그인 게이트웨이 통합 및 parking-radar 인증 경계를 확인한 뒤 배포를 판단한다.
