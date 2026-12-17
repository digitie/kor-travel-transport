## 2026-12-17 — Common 고정 커밋 정렬·옛 tgz 정리·native 복구 센서 채택

- backend의 `kor-travel-common` 고정 커밋을 `04c7ea3`에서 Common main `51a7a81`로 옮겼다. 두 커밋의 Python 패키지 트리(`de627eeb…`)가 같아 설치 내용은 1.6.0 그대로이고, 워크플로의 Common 참조와 같은 SHA가 된다.
- 두 프런트(`frontend/`, 관리 UI)의 `vendor/`에서 package.json·lock·원장이 참조하지 않는 옛 0.x 공용 tgz 26개를 지웠다. 1.4.0과 지도·lightningcss·radix 보정본은 유지한다.
- 조사: `services/`의 `for attempt in range(2)` 6곳은 공용 `dagster_retry.retry_in_op`으로 옮기지 않는다. 버스 터미널·철도역·항구·주차장 4곳은 일시 오류 재시도가 아니라 빈/급감 집합을 한 번 더 받아 확인하는 검증이고, export 2곳은 HTTP 요청·준비 예산 안의 DB 경합 재시도다. `retry_in_op`은 op 본문 전체를 다시 도는 decorator라 원천별 실패 집계·응답 보관 의미가 바뀐다. op 단위 재시도는 이미 `RetryPolicy` + 공용 `RETRY_WAIT_EXECUTOR`(multiprocess)를 쓴다.
- 공용 `native_incarnation_recovery_sensor`를 붙였다(`app/dagster/native_recovery.py`). geo와 같이 `TRANSPORT_DAGSTER_NATIVE_RECOVERY_REPOSITORY_ORIGIN_ID`에 운영 RemoteRepositoryOrigin ID(40자 hex)를 줄 때만 기본 STOPPED로 등록한다. 옛 컨테이너 init보다 먼저 시작한 이 location의 native STARTED run만 `RUN_WORKER_RESTART`로 닫는다. `app/dagster/recovery.py`의 도메인 `collection_runs` 회수와 게시 fencing(`OwnerLease`)은 그대로이고, run이 먼저 닫히면 회수가 다음 tick에 그 행을 정리할 뿐이다. code-server heartbeat probe의 고아 run 정리와 대상이 겹치지만 둘 다 상태를 다시 읽은 뒤에만 실패를 기록한다. 정의 등록은 `definitions.py` 끝의 `Definitions.merge` 한 곳이다.
- 조사: `components/ui/badge-variants.ts`는 공용 `Badge`에 덧입히는 recipe이고 공용 `badgeVariants`에는 success·warning·info·neutral 변형이 없다. 공용에 상태 변형이 생긴 뒤 Weather와 함께 지운다.
- 다음: 운영 origin ID를 확인해 env에 넣고 센서를 켠 뒤 첫 정산 로그를 본다(배포 별도). 공용 UI 상태 배지 변형 채택. heartbeat reaper와 incarnation 센서 중 하나로 모으는 결정은 Common·Manager에서 한다.
