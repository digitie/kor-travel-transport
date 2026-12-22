## 2026-12-23 — CI backend 시험을 runner마다 pytest 3개로 함께 실행

- `backend-tests` 네 runner가 각각 pytest 3개를 함께 돌린다. 조각은 12개이고 시험은 빼지 않는다.
- 시험이 표를 비우므로 pytest마다 데이터베이스를 따로 준다. migration은 한 번만 하고 PostgreSQL 18의
  `CREATE DATABASE ... TEMPLATE`로 복제한다. 새 의존성과 `conftest.py` 변경은 없다.
- 집계 job `backend`의 이름은 그대로다. 12개 조각의 합이 전체 수집 목록과 같은지 확인하고, 기록을 남기지 못하고
  죽은 조각도 실패로 본다.
- 파일별 소요 시간을 최근 성공한 실행 5건의 중앙값으로 갱신했다. 옛 파일 때문에 네 shard가 10분에서 17분까지
  벌어져 있었다.
- 함께 돌린 실행의 시간으로 다시 계획해 봤지만 나아지지 않아 되돌렸다(가장 긴 shard 8.3·8.4분 → 9.8분). 같은 파일
  (`test_places_revision_cache.py`)이 158초에서 318초까지 걸릴 만큼 runner마다 속도가 다르다.
  `test_parking_analytics_incremental.py`가 있는 shard는 세 번 모두 8분을 넘었는데 원인은 확인하지 않았다.
- 시험 이름을 기준 실행(#464)과 비교했다. 기존 4,543건이 모두 한 번씩 실행됐고 도구 시험 12건이 더해졌다. 건너뛴
  시험은 13건으로 같다.
- 다음: 병합 뒤 PR이 10건쯤 모이면 대기 시간을 다시 잰다.
