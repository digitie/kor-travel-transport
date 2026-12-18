## 2026-12-18 — common 1.8.x·ui 1.6.x·vworld-map 1.1.0 채택(`claude/commonize-phase2`)

- common을 py-v1.8.0/ui-v1.6.0 태그 커밋 `06e972e5`에 임시 고정했다(소유자: 1.8.1 태그가 나오면 1.8.1로 한 번에 정식 재고정).
  npm은 같은 커밋에서 `npm pack`한 ui·tokens·toast 1.6.0(관리·공개 프런트, 공개 `parking-ui` 의존도 1.6.0).
- vworld-map-web·core 1.1.0(release asset, integrity가 common 원장과 같음)과 source submodule `34b6b8be`. 관리 지도·MCP 유가 위젯의
  실패·로딩 표시를 공용 `MapStatusOverlay`·`createMapStatusFallback`(`lib/map-error-fallback.ts`)으로 바꿨다. 원본 오류는 VWorld 키가 URL
  경로에 있어 남기지 않고 code만 남긴다. 다시 시도할 수 없는 실패(키 없음·WebGL)는 목록 보기를 안내한다. 앱 `MapUnavailable`과 상태줄
  "지도 키 없음" 알림은 지웠다(타일 오류 알림은 그대로). e2e는 `data-slot="map-status-overlay"`로 본다.
- task 원장: common `templates/task-ledger/transport.toml` → `docs/task-ledger.toml` + 재사용 workflow `task-ledger-check`(lint·삭제 검사 로컬 통과).
- 고아 run 단일 닫기(`close_orphan_run`)는 앱 코드 변경 없이 heartbeat reaper·recovery sensor가 함께 쓴다(앱 고유 정산 코드 없음).
- BFF(`admin-bff`)·`formatBytes`는 이 앱이 쓰지 않는다. 가림 출력 변화로 깨진 backend 시험은 없었다.
- 로그인 실패 제한 이관은 #417이 아직 열려 있어 보류.
