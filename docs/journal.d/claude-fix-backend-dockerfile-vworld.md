## 2026-12-18 — backend Dockerfile vendor tgz 이름을 1.1.0으로(#422 후속)

- #422가 `vworld-map-core`·`vworld-map-web` vendor tgz를 1.1.0으로 바꾸면서 `backend/Dockerfile`의 fuel MCP UI stage COPY는 옛 이름(1.0.1·1.0.4)을 그대로 두어 main에서 backend 이미지가 빌드되지 않았다(odroid 배포 빌드에서 `COPY source가 없거나 전부 제외됐습니다`로 발견).
- COPY 줄만 1.1.0 두 파일로 고쳤다. `packages/kor-travel-fuel-mcp-ui`의 package.json·lock은 이미 1.1.0을 가리킨다.
