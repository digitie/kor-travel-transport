## 2026-12-22 — 웹 이미지에 실행 파일만 담기

- 공개 웹과 관리 웹 이미지가 Next standalone이 고른 파일만 담고 `node server.js`로 뜬다. eslint와 typescript 같은 개발 도구가 빠졌다. 이미지 최적화는 쓰지 않아 껐다.
- Compose는 시작 명령 대신 `PORT`를 준다. 포트는 전과 같다.
- 이미지 안의 `verify-web-runtime.cjs`는 transport만의 항목(배포 revision, 전체 이력 API, 지도 worker)을 본다. 공통 항목은 Common 검사가 맡는다.
- 격리 e2e는 배포와 같은 서버로 돈다. `npm run start`의 인자는 전과 같다.
- 다음: Common 1.9.0 적용과 의존성 갱신.
