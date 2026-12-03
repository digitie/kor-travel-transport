"""고속도로 관측 이력을 `observed_at` 하루 범위 분할 표로 바꾸고 기존 표를 첫 분할로 붙인다(보존 정리의 전제).

근거(odroid 공용 PostgreSQL 18.6 `kor_travel_transport`, 읽기 전용 조회, 2026-12-04):

* `highway_traffic_snapshots` 38 GB(heap 26·인덱스 12 GB), 2026-10-14부터 지운 적이 없다(`n_tup_del` 0). 하루 약 63만 행이 늘고
  PG 볼륨은 95%(남은 약 52 GB)다.
* 행을 지워 보존하면(DELETE) 같은 양의 WAL·FPI를 한 번 더 쓰고, 지운 자리를 치우는 VACUUM이 매번 인덱스 전체를 훑는다. 파일은
  줄지 않는다(오래된 행이 파일 앞쪽에 있어 끝을 자를 수 없다). 0055로 새 행은 4.7배 작아졌지만 옛 행 공간 약 26 GB는 표를 다시 쓰지
  않으면 돌려받지 못한다 — 다시 쓰기(VACUUM FULL·pg_repack)는 표 크기만큼 임시 공간과 긴 잠금이 필요해 이 서버에서 할 수 없다.
* 하루 범위 분할이면 보존은 오래된 분할을 떼어(`DETACH ... CONCURRENTLY`) 지우는 것(파일 삭제)이다. WAL·VACUUM 비용이 없고
  디스크를 바로 돌려준다. 기존 표는 통째로 첫 분할(`MINVALUE`~전환 시각)이 되므로 보존 기간이 지나면 38 GB가 한 번에 빠진다.

단계(같은 SQL을 온라인·오프라인 모두 쓴다. 각 단계는 따로 commit한다):

1. 기존 표에 `CHECK (observed_at < T) NOT VALID`를 단다(ACCESS EXCLUSIVE 순간). T는 지금부터 24~48시간 뒤의 UTC 자정이다
   (기존 행에 그보다 늦은 관측이 있으면 그 다음 자정). 이미 있고 T가 6시간 넘게 남았으면 그대로 쓴다(재실행).
2. `VALIDATE CONSTRAINT`(SHARE UPDATE EXCLUSIVE): 표를 한 번 끝까지 읽는다(운영 heap 26 GB, 수 분~수십 분). 수집 INSERT·조회를 막지
   않는다. 이 검증이 있어야 3의 ATTACH가 표를 다시 읽지 않는다.
3. 한 transaction(문장 하나): 기존 표를 `highway_traffic_snapshots_legacy`로 이름을 바꾸고 인덱스 이름에 `_legacy`를 붙인다. 같은
   열(`LIKE ... INCLUDING DEFAULTS`)의 분할 부모를 원래 이름으로 만들고 시간 우선 유일 키·통계 인덱스 둘을 정의한 뒤 기존 표를
   `FOR VALUES FROM (MINVALUE) TO (T)`로 붙인다(1·2의 검증된 CHECK로 표를 읽지 않고, 0054에서 만든 같은 정의의 인덱스를 그대로
   붙인다 — 새로 만드는 인덱스가 없다). T부터 7일치 하루 분할을 미리 만든다. id 일련번호는 부모 소유로 옮긴다(기존 표를 지워도 남게).
   함께 지우는 것: 이 표를 가리키는 `highway_traffic_current.snapshot_id` FK(분할 부모에는 id 단독 유일 키가 없다. 값은 출처 표시로
   남는다), `collection_run_id` FK와 그 인덱스(248 MB, 운영 사용 0회 — `collection_runs` 행을 지우지 않으므로 FK 동작이 없다).
   잠금: 기존 표·`highway_traffic_current` ACCESS EXCLUSIVE를 순간만(표를 읽지 않는다). 수집을 멈춘 창에서 한다.

분할 부모에는 기본키가 없다(분할 표의 기본키는 분할 열을 포함해야 하고, 기존 표의 id 기본키 인덱스를 붙일 수 없다). 행 식별은
시간 우선 유일 키 `(source, observed_at, identity_key)`가 맡고 수집의 갱신도 이 키로 한다. 분할 만들기·보존 정리는
`app.services.highway_retention`(매일 `highway_retention_job`)이 한다.

호출자가 연 transaction 안에서 단계 실행할 때(시험)는 세 단계를 같은 transaction에서 차례로 실행한다. SQLite는 분할이 없다.
downgrade는 모든 분할의 행을 기존 표(보존 정리로 이미 지웠으면 새 일반 표)로 모아 되돌린다 — 운영 롤백은 downgrade가 아니라
`alembic stamp 0055_highway_drop_raw_item`이다(0055 코드는 분할 부모에도 그대로 INSERT·조회한다).
"""

from alembic import op

revision = "0056_highway_traffic_partition"
down_revision = "0055_highway_drop_raw_item"
branch_labels = None
depends_on = None

TABLE = "highway_traffic_snapshots"
LEGACY = "highway_traffic_snapshots_legacy"
BOUND = "ck_highway_traffic_snapshots_legacy_bound"
#: 마이그레이션이 전환 시각부터 미리 만드는 하루 분할 수. 이후는 매일 `highway_retention_job`이 이어 만든다.
PREMAKE_DAYS = 7
LOCK_TIMEOUT = "60s"
#: 3단계는 표를 읽지 않는 카탈로그 변경뿐이다.
CUTOVER_TIMEOUT = "300s"

_IS_PLAIN = f"(SELECT relkind FROM pg_class WHERE oid = '{TABLE}'::regclass) = 'r'"
_BOUND_VALUE = (
    "(SELECT substring(pg_get_constraintdef(oid) FROM '''([^'']+)''')::timestamptz FROM pg_constraint "
    f"WHERE conname = '{BOUND}' AND conrelid = '{TABLE}'::regclass"
)

#: 1. 전환 시각 T의 CHECK(NOT VALID). 이미 분할이면 아무것도 하지 않는다. T는 기존 행의 가장 늦은 관측(원천 시각 오류로 미래일 수
#: 있다 — `ix_highway_traffic_statistics_observed` 끝 한 항목) 다음 UTC 자정보다 앞서지 않는다.
ADD_BOUND = f"""DO $$
DECLARE
  bound timestamptz;
  validated boolean;
  latest timestamptz;
  wanted timestamptz;
BEGIN
  IF NOT {_IS_PLAIN} THEN RETURN; END IF;
  SELECT max(observed_at) INTO latest FROM {TABLE};
  wanted := date_trunc('day', (now() AT TIME ZONE 'UTC') + interval '2 days') AT TIME ZONE 'UTC';
  IF latest IS NOT NULL THEN
    wanted := greatest(wanted, date_trunc('day', (latest AT TIME ZONE 'UTC') + interval '1 day') AT TIME ZONE 'UTC');
  END IF;
  bound := {_BOUND_VALUE});
  SELECT convalidated INTO validated FROM pg_constraint WHERE conname = '{BOUND}' AND conrelid = '{TABLE}'::regclass;
  IF bound IS NOT NULL AND bound >= now() + interval '6 hours' AND (validated OR bound > latest) THEN RETURN; END IF;
  IF bound IS NOT NULL THEN
    ALTER TABLE {TABLE} DROP CONSTRAINT {BOUND};
  END IF;
  EXECUTE 'ALTER TABLE {TABLE} ADD CONSTRAINT {BOUND} CHECK (observed_at < ' || quote_literal(wanted)
          || '::timestamptz) NOT VALID';
END $$"""

#: 2. 기존 행 검증(표 한 번 읽기, 쓰기를 막지 않는다).
VALIDATE_BOUND = f"""DO $$
BEGIN
  IF {_IS_PLAIN} AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{BOUND}'
                             AND conrelid = '{TABLE}'::regclass AND NOT convalidated) THEN
    ALTER TABLE {TABLE} VALIDATE CONSTRAINT {BOUND};
  END IF;
END $$"""

#: 3. 전환(카탈로그만, 한 transaction).
CUTOVER = f"""DO $$
DECLARE
  bound timestamptz;
  day timestamptz;
BEGIN
  IF NOT {_IS_PLAIN} THEN RETURN; END IF;
  bound := {_BOUND_VALUE} AND convalidated);
  IF bound IS NULL THEN
    RAISE EXCEPTION '{BOUND} 가 없거나 검증되지 않았다. migration을 다시 실행한다';
  END IF;
  IF bound < now() + interval '1 hour' THEN
    RAISE EXCEPTION USING MESSAGE = '전환 시각 ' || bound || ' 이 너무 가깝다. migration을 다시 실행하면 새 시각으로 검증한다';
  END IF;
  ALTER TABLE highway_traffic_current DROP CONSTRAINT IF EXISTS highway_traffic_current_snapshot_id_fkey;
  ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS highway_traffic_snapshots_collection_run_id_fkey;
  DROP INDEX IF EXISTS ix_highway_traffic_collection_run_id;
  ALTER TABLE {TABLE} RENAME TO {LEGACY};
  ALTER INDEX highway_traffic_snapshots_pkey RENAME TO {LEGACY}_pkey;
  ALTER INDEX uq_highway_traffic_snapshot RENAME TO uq_highway_traffic_snapshot_legacy;
  ALTER INDEX ix_highway_traffic_statistics_observed RENAME TO ix_highway_traffic_statistics_observed_legacy;
  ALTER INDEX ix_highway_traffic_statistics_route_observed RENAME TO ix_highway_traffic_statistics_route_observed_legacy;
  CREATE TABLE {TABLE} (LIKE {LEGACY} INCLUDING DEFAULTS) PARTITION BY RANGE (observed_at);
  ALTER SEQUENCE highway_traffic_snapshots_id_seq OWNED BY {TABLE}.id;
  ALTER TABLE {TABLE} ADD CONSTRAINT uq_highway_traffic_snapshot UNIQUE (source, observed_at, identity_key);
  CREATE INDEX ix_highway_traffic_statistics_observed ON {TABLE} (observed_at, route_no, direction)
    INCLUDE (speed, free_flow_speed);
  CREATE INDEX ix_highway_traffic_statistics_route_observed ON {TABLE} (route_no, observed_at, direction)
    INCLUDE (speed, free_flow_speed);
  EXECUTE 'ALTER TABLE {TABLE} ATTACH PARTITION {LEGACY} FOR VALUES FROM (MINVALUE) TO (' || quote_literal(bound) || ')';
  FOR offset_days IN 0..{PREMAKE_DAYS - 1} LOOP
    day := bound + offset_days * interval '1 day';
    EXECUTE 'CREATE TABLE ' || quote_ident('{TABLE}_p' || to_char(day AT TIME ZONE 'UTC', 'YYYYMMDD'))
            || ' PARTITION OF {TABLE} FOR VALUES FROM (' || quote_literal(day) || ') TO ('
            || quote_literal(day + interval '1 day') || ')';
  END LOOP;
END $$"""

#: downgrade: 모든 분할의 행을 일반 표 하나로 모은다(운영 롤백은 stamp — 모듈 설명).
MERGE_BACK = f"""DO $$
DECLARE
  part record;
  columns text;
BEGIN
  IF (SELECT relkind FROM pg_class WHERE oid = '{TABLE}'::regclass) <> 'p' THEN RETURN; END IF;
  SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum) INTO columns FROM pg_attribute
   WHERE attrelid = '{TABLE}'::regclass AND attnum > 0 AND NOT attisdropped;
  IF EXISTS (SELECT 1 FROM pg_inherits WHERE inhparent = '{TABLE}'::regclass AND inhrelid = to_regclass('{LEGACY}')) THEN
    ALTER TABLE {TABLE} DETACH PARTITION {LEGACY};
  ELSE
    CREATE TABLE {LEGACY} (LIKE {TABLE} INCLUDING DEFAULTS);
    ALTER TABLE {LEGACY} ADD CONSTRAINT {LEGACY}_pkey PRIMARY KEY (id);
    ALTER TABLE {LEGACY} ADD CONSTRAINT uq_highway_traffic_snapshot_legacy UNIQUE (source, observed_at, identity_key);
    CREATE INDEX ix_highway_traffic_statistics_observed_legacy ON {LEGACY} (observed_at, route_no, direction)
      INCLUDE (speed, free_flow_speed);
    CREATE INDEX ix_highway_traffic_statistics_route_observed_legacy ON {LEGACY} (route_no, observed_at, direction)
      INCLUDE (speed, free_flow_speed);
  END IF;
  ALTER TABLE {LEGACY} DROP CONSTRAINT IF EXISTS {BOUND};
  FOR part IN SELECT inhrelid::regclass AS name FROM pg_inherits WHERE inhparent = '{TABLE}'::regclass LOOP
    EXECUTE 'INSERT INTO {LEGACY} (' || columns || ') SELECT ' || columns || ' FROM ' || part.name::text;
  END LOOP;
  ALTER SEQUENCE highway_traffic_snapshots_id_seq OWNED BY {LEGACY}.id;
  DROP TABLE {TABLE};
  ALTER TABLE {LEGACY} RENAME TO {TABLE};
  ALTER INDEX {LEGACY}_pkey RENAME TO highway_traffic_snapshots_pkey;
  ALTER INDEX uq_highway_traffic_snapshot_legacy RENAME TO uq_highway_traffic_snapshot;
  ALTER INDEX ix_highway_traffic_statistics_observed_legacy RENAME TO ix_highway_traffic_statistics_observed;
  ALTER INDEX ix_highway_traffic_statistics_route_observed_legacy RENAME TO ix_highway_traffic_statistics_route_observed;
  CREATE INDEX ix_highway_traffic_collection_run_id ON {TABLE} (collection_run_id);
  ALTER TABLE {TABLE} ADD CONSTRAINT highway_traffic_snapshots_collection_run_id_fkey
    FOREIGN KEY (collection_run_id) REFERENCES collection_runs (id) ON DELETE SET NULL;
  UPDATE highway_traffic_current AS c SET snapshot_id = NULL
   WHERE snapshot_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {TABLE} s WHERE s.id = c.snapshot_id);
  ALTER TABLE highway_traffic_current ADD CONSTRAINT highway_traffic_current_snapshot_id_fkey
    FOREIGN KEY (snapshot_id) REFERENCES {TABLE} (id) ON DELETE SET NULL;
END $$"""


def _postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _in_external_transaction() -> bool:
    return bool(getattr(op.get_context(), "_in_external_transaction", False))


def upgrade() -> None:
    if not _postgresql():
        return
    if _in_external_transaction():
        for statement in (ADD_BOUND, VALIDATE_BOUND, CUTOVER):
            op.execute(statement)
        return
    with op.get_context().autocommit_block():
        op.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        try:
            op.execute(ADD_BOUND)
            # 표 전체 검증 읽기에는 문장 상한을 두지 않는다(잠금 대기 상한만).
            op.execute("SET statement_timeout = 0")
            op.execute(VALIDATE_BOUND)
            op.execute(f"SET statement_timeout = '{CUTOVER_TIMEOUT}'")
            op.execute(CUTOVER)
        finally:
            op.execute("RESET statement_timeout")
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    if not _postgresql():
        return
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(MERGE_BACK)
