## 2026-12-22 — 웹 이미지에 실행 파일만 담기

- 공개 웹과 관리 웹 이미지가 Next standalone이 고른 파일만 담고 `node server.js`로 뜬다. eslint와 typescript 같은 개발 도구가 빠졌다. 이미지 최적화는 쓰지 않아 껐다.
- 웹 네 개의 Compose 시작 명령이 새 이미지와 옛 이미지를 모두 띄운다. 포트는 전과 같다. Compose를 먼저, 이미지를 나중에 바꾼다. 되돌릴 때는 이미지가 먼저다([배포](runbooks/deployment.md)).
- 이미지 안의 `verify-web-runtime.cjs`는 transport만의 항목(배포 revision, 전체 이력 API, 지도 worker)을 본다. 공통 항목은 Common 검사가 맡는다.
- 격리 e2e는 배포와 같은 서버로 돈다. `npm run start`의 인자는 전과 같다.
- 다음: Common 1.9.0 적용과 의존성 갱신.
