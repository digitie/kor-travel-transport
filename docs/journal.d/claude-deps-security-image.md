## 2026-12-22 — 웹 이미지에 실행 파일만 담기

- 공개 웹과 관리 웹 이미지가 Next standalone이 고른 파일만 담고 `node server.js`로 뜬다. eslint와 typescript 같은 개발 도구가 빠졌다. 이미지 최적화는 쓰지 않아 껐다.
- 웹 네 개의 Compose 시작 명령이 새 이미지와 옛 이미지를 모두 띄운다. 포트는 전과 같다. Compose를 먼저, 이미지를 나중에 바꾼다. 되돌릴 때는 이미지가 먼저다([배포](runbooks/deployment.md)).
- 이미지 안의 `verify-web-runtime.cjs`는 배포 revision, 전체 이력 API, 지도 worker, 정적 파일, 비밀번호 모듈을 본다. 개발 도구와 CPU 검사는 ui 1.9.0부터 있는 공용 검사가 맡는다.
- 격리 e2e는 배포와 같은 서버로 돈다. `npm run start`의 인자는 전과 같다.
- 공개 웹(12303)도 대상이다. core 배포가 공개 웹을 함께 바꾸므로 backend만 고친 release라도 `docker-compose.shared.yml`을 먼저 바꾼다.
- 다음: CI에서 이미지를 만들어 띄우는 검사. Common 1.9.0과 의존성 갱신은 별도 PR이다.
