## 2026-12-30 — 일정 편집 시 조회량과 겹침 계산 시간 개선

- 선택한 수집 작업의 최근 30건만 조회한다. 같은 시각에 시작한 실행은 실행 ID로 정렬한다. 전체 정지 상태의 유효기간이 지났으면 복원 여부를 다시 확인한다.
- [Common #388](https://github.com/digitie/kor-travel-common/pull/388)의 Python 1.19.2 제작 커밋 `06c584f6d889920cc1ac115fda8741d6b702e321`과 [검사 기준](https://github.com/digitie/kor-travel-common/commit/9cc2902c0d8eb3f15f148e09b9aed5fdad452b30)을 적용한다. 화면 패키지는 1.18.1을 유지한다.
- DB 스키마와 기존 수집 주기는 변경하지 않는다.
