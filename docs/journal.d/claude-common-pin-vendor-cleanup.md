## 2026-12-17 — Common Python 고정 커밋 정렬과 안 쓰는 공용 tgz 정리

- backend의 `kor-travel-common` 고정 커밋을 `04c7ea3`에서 Common main `51a7a81`로 옮겼다. 두 커밋의 Python 패키지 트리(`de627eeb…`)가 같아 설치 내용은 1.6.0 그대로이고, 워크플로의 Common 참조와 같은 SHA가 된다.
- 두 프런트(`frontend/`, 관리 UI)의 `vendor/`에서 package.json·lock·원장이 참조하지 않는 옛 0.x 공용 tgz 26개를 지웠다. 1.4.0과 지도·lightningcss·radix 보정본은 유지한다.
- 다음: services 재시도 루프와 Dagster 복구 센서를 Common으로 옮긴다.
