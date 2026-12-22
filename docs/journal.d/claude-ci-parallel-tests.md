## 2026-12-23 — CI backend 시험을 runner마다 pytest 3개로 함께 실행

- `backend-tests` 네 runner가 각각 pytest 3개를 함께 돌린다. 조각은 12개이고 시험은 빼지 않는다.
- 시험이 표를 비우므로 pytest마다 데이터베이스를 따로 준다. migration은 한 번만 하고 PostgreSQL 18의
  `CREATE DATABASE ... TEMPLATE`로 복제한다. 새 의존성과 `conftest.py` 변경은 없다.
- 집계 job `backend`의 이름은 그대로다. 12개 조각의 합이 전체 수집 목록과 같은지 확인하고, 기록을 남기지 못하고
  죽은 조각도 실패로 본다.
- 파일별 소요 시간을 최근 성공한 실행 5건의 중앙값으로 갱신했다. 옛 파일 때문에 네 shard가 10분에서 17분까지
  벌어져 있었다.
- 다음: 병합 뒤 PR이 10건쯤 모이면 대기 시간을 다시 잰다.
