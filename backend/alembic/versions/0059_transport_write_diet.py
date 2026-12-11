"""쓰기마다 비용만 내고 읽는 곳이 없는 인덱스·FK·중복 열을 지우고, 대상별 영수증 조회 인덱스를 만든다(2026-12-11 odroid 실측).

근거(odroid 공용 PostgreSQL 18.6 `kor_travel_transport`, 읽기 전용 — `kor_travel_geo`의 클러스터 `pg_stat_statements`를 transport
dbid로 거른 값(2026-11-17부터)과 `pg_stat_user_tables`·`pg_stat_user_indexes`(서버 시작 2026-11-09부터)):

* `raw_api_responses` — `source = ? AND endpoint = ? ORDER BY received_at DESC, id DESC LIMIT 1`(장소 위치 보강·카카오 장소·항만
  호출이 대상마다 마지막 영수증을 본다) 62만 회·평균 36 ms·누적 22,431초. 인덱스가 `source` 하나라 그 원천의 응답(최대 6만 행)을
  모두 읽어 정렬했다. → `(source, endpoint, received_at DESC, id DESC)`와 하루 호출 수용 `(source, received_at)`. `source` 단독은
  둘이 대신한다.
* `fuel_price_snapshots`(heap 5.9 GB·인덱스 9개 1.6 GB, 수집당 약 6만 행 upsert) — upsert 1,685문장 평균 6.0초·누적 10,180초·
  WAL 39 GB(행당 약 11.6 KB).
  - `raw_item_json`이 행 평균 1,068바이트 중 985바이트(92%, 표본 0.1%)다. 주유소 항목 원본 전체를 유종마다 다시 쓴 값이고 같은
    원본이 `fuel_stations.raw_item_json`에 있다. 코드는 이 열을 읽지 않는다. → 열 삭제.
  - 쓰기만 하는 인덱스: `ix_fuel_prices_latest_lookup`(347 MB, 사용 0 — 전 이력 재계산은 시험·수동 복구뿐),
    `ix_fuel_prices_station_collected`(93 MB, 0), `ix_fuel_prices_product_collected`(47 MB, 0), `ix_fuel_prices_product_observed`
    (104 MB, 3), `ix_fuel_prices_collection_run_id`(43 MB, 119 — 저장 전후 개수 세기에만 썼다. 이제 RETURNING으로 센다). → 삭제.
  - `collection_run_id` → `collection_runs` FK: 행마다 `SELECT ... FOR KEY SHARE`(클러스터 누적 4,330만 회·3,636초 중 이 표 몫).
    실행 행은 지우지 않으므로 ON DELETE SET NULL도 일하지 않는다. → FK 삭제(열은 둔다).
* `fuel_latest_prices`(6만 행) — 수집마다 모든 행의 세대 표지 `collected_at`·`snapshot_id`를 바꾼다. UPDATE 344만 회 중 HOT 6만
  (1.7%): `snapshot_id` 인덱스(19 MB, 사용 99)에 걸려 HOT이 될 수 없었다. 그 인덱스와 FK(`fuel_price_snapshots` CASCADE — 원본을
  지우는 경로가 없다)는 갱신마다 인덱스 쓰기와 행마다 FK 확인만 낸다. → FK·인덱스 삭제, `fillfactor=50`(새 페이지부터 — 다음
  수집이 모든 행을 새 판으로 옮기며 절반씩 빈 페이지에 놓는다).
* `highway_incident_snapshots`(인덱스 9개) — 수집마다 재관측 행의 `collected_at`을 한 행씩 UPDATE(43만 회·HOT 0). 같은 첫 열을 가진
  인덱스가 있는 `ix_highway_incidents_collected_at`(recent_cover가 대신)·`ix_highway_incidents_observed`(statistics_observed가 대신)와
  사용 0인 `ix_highway_incidents_collection_run_id`, 그리고 `collection_runs` FK를 지운다. 행 단위 문장 자체는 코드에서 묶음으로 바꿨다.
* `highway_traffic_five_minute_statistics` — `ix_highway_traffic_five_minute_statistics_bucket_route`(67 MB)가 유일 키
  `uq_highway_traffic_five_minute_statistics`(48 MB)와 같은 열·같은 순서다. → 삭제.

열 삭제 뒤 `fuel_price_snapshots`를 `CLUSTER ... USING fuel_price_snapshots_pkey`로 한 번 다시 쓴다(id 순서 = 이미 물리 순서). 지운 열
값이 빠져 heap이 약 1/10이 되고, 새 작은 행이 기존 페이지 틈마다 흩어져 들어가며 checkpoint 뒤 페이지 전체를 WAL에 쓰는 일을
없앤다. 다시 쓰는 동안 그 표는 ACCESS EXCLUSIVE다(유가 가격 이력·통계 조회가 기다린다 — 로컬 188만 행 실측은 아래 journal). 인덱스
생성은 표 크기(raw 52 MB heap)상 수 초다. 잠금은 표마다 5초씩 최대 24번 재시도한다(0055와 같은 방식).

downgrade는 인덱스·FK·빈 열을 되살린다(지운 원본 값은 돌아오지 않는다).
"""

from alembic import op

revision = "0059_transport_write_diet"
down_revision = "0058_highway_current_set"
branch_labels = None
depends_on = None

LOCK_TIMEOUT = "5s"
ATTEMPTS = 24
RETRY_SLEEP = 5


def _retrying(body: str) -> str:
    """ACCESS EXCLUSIVE·SHARE 문장 묶음을 짧은 잠금 대기 × 재시도로 감싼 DO 블록(시도마다 subtransaction)."""
    return (
        "DO $$ DECLARE attempt integer := 0; BEGIN "
        f"PERFORM set_config('lock_timeout', '{LOCK_TIMEOUT}', true); "
        f"LOOP BEGIN {body} RETURN; "
        "EXCEPTION WHEN lock_not_available THEN attempt := attempt + 1; "
        f"IF attempt >= {ATTEMPTS} THEN RAISE; END IF; PERFORM pg_sleep({RETRY_SLEEP}); "
        "END; END LOOP; END $$"
    )


UPGRADE = (
    _retrying(
        "CREATE INDEX IF NOT EXISTS ix_raw_api_responses_source_endpoint_received "
        "ON raw_api_responses (source, endpoint, received_at DESC, id DESC); "
        "CREATE INDEX IF NOT EXISTS ix_raw_api_responses_source_received ON raw_api_responses (source, received_at); "
        "DROP INDEX IF EXISTS ix_raw_api_responses_source;"
    ),
    _retrying(
        "ALTER TABLE fuel_latest_prices DROP CONSTRAINT IF EXISTS fuel_latest_prices_snapshot_id_fkey; "
        "DROP INDEX IF EXISTS ix_fuel_latest_prices_snapshot_id; "
        "ALTER TABLE fuel_latest_prices SET (fillfactor = 50);"
    ),
    _retrying(
        "ALTER TABLE fuel_price_snapshots DROP CONSTRAINT IF EXISTS fuel_price_snapshots_collection_run_id_fkey; "
        "DROP INDEX IF EXISTS ix_fuel_prices_latest_lookup; "
        "DROP INDEX IF EXISTS ix_fuel_prices_station_collected; "
        "DROP INDEX IF EXISTS ix_fuel_prices_product_collected; "
        "DROP INDEX IF EXISTS ix_fuel_prices_product_observed; "
        "DROP INDEX IF EXISTS ix_fuel_prices_collection_run_id; "
        "ALTER TABLE fuel_price_snapshots DROP COLUMN IF EXISTS raw_item_json;"
    ),
    # 열 삭제만으로는 기존 행의 값(heap 5.9 GB 중 약 92%)이 남는다. 그대로 두면 새 작은 행(약 90바이트)이 기존 페이지마다 남은
    # 몇백 바이트 틈으로 흩어져 들어가, checkpoint 뒤 첫 수정마다 그 페이지 전체(8 KB)를 WAL에 쓴다(로컬 실측: 수집 한 번의 heap
    # FPI 20 MB → 225 MB). 표를 한 번 다시 써서(지운 열 값은 NULL로 다시 쓰인다) 공간을 돌려받고 새 행이 끝에 붙게 한다.
    _retrying("CLUSTER fuel_price_snapshots USING fuel_price_snapshots_pkey;"),
    _retrying(
        "ALTER TABLE highway_incident_snapshots DROP CONSTRAINT IF EXISTS highway_incident_snapshots_collection_run_id_fkey; "
        "DROP INDEX IF EXISTS ix_highway_incidents_collected_at; "
        "DROP INDEX IF EXISTS ix_highway_incidents_observed; "
        "DROP INDEX IF EXISTS ix_highway_incidents_collection_run_id;"
    ),
    _retrying("DROP INDEX IF EXISTS ix_highway_traffic_five_minute_statistics_bucket_route;"),
)

DOWNGRADE = (
    _retrying(
        "CREATE INDEX IF NOT EXISTS ix_highway_traffic_five_minute_statistics_bucket_route "
        "ON highway_traffic_five_minute_statistics (bucket_start, route_no_key, direction_key);"
    ),
    _retrying(
        "CREATE INDEX IF NOT EXISTS ix_highway_incidents_collected_at ON highway_incident_snapshots (collected_at); "
        "CREATE INDEX IF NOT EXISTS ix_highway_incidents_observed ON highway_incident_snapshots (observed_at); "
        "CREATE INDEX IF NOT EXISTS ix_highway_incidents_collection_run_id ON highway_incident_snapshots (collection_run_id); "
        "UPDATE highway_incident_snapshots h SET collection_run_id = NULL WHERE collection_run_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM collection_runs r WHERE r.id = h.collection_run_id); "
        "ALTER TABLE highway_incident_snapshots ADD CONSTRAINT highway_incident_snapshots_collection_run_id_fkey "
        "FOREIGN KEY (collection_run_id) REFERENCES collection_runs(id) ON DELETE SET NULL;"
    ),
    _retrying(
        "ALTER TABLE fuel_price_snapshots SET WITHOUT CLUSTER; "
        "ALTER TABLE fuel_price_snapshots ADD COLUMN IF NOT EXISTS raw_item_json JSONB; "
        "CREATE INDEX IF NOT EXISTS ix_fuel_prices_collection_run_id ON fuel_price_snapshots (collection_run_id); "
        "CREATE INDEX IF NOT EXISTS ix_fuel_prices_product_observed ON fuel_price_snapshots (product_code, observed_at); "
        "CREATE INDEX IF NOT EXISTS ix_fuel_prices_product_collected ON fuel_price_snapshots (product_code, collected_at); "
        "CREATE INDEX IF NOT EXISTS ix_fuel_prices_station_collected ON fuel_price_snapshots (fuel_station_id, collected_at); "
        "CREATE INDEX IF NOT EXISTS ix_fuel_prices_latest_lookup "
        "ON fuel_price_snapshots (fuel_station_id, product_code, collected_at DESC, id DESC); "
        "UPDATE fuel_price_snapshots f SET collection_run_id = NULL WHERE collection_run_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM collection_runs r WHERE r.id = f.collection_run_id); "
        "ALTER TABLE fuel_price_snapshots ADD CONSTRAINT fuel_price_snapshots_collection_run_id_fkey "
        "FOREIGN KEY (collection_run_id) REFERENCES collection_runs(id) ON DELETE SET NULL;"
    ),
    _retrying(
        "ALTER TABLE fuel_latest_prices RESET (fillfactor); "
        "CREATE INDEX IF NOT EXISTS ix_fuel_latest_prices_snapshot_id ON fuel_latest_prices (snapshot_id); "
        "DELETE FROM fuel_latest_prices l WHERE NOT EXISTS (SELECT 1 FROM fuel_price_snapshots f WHERE f.id = l.snapshot_id); "
        "ALTER TABLE fuel_latest_prices ADD CONSTRAINT fuel_latest_prices_snapshot_id_fkey "
        "FOREIGN KEY (snapshot_id) REFERENCES fuel_price_snapshots(id) ON DELETE CASCADE;"
    ),
    _retrying(
        "CREATE INDEX IF NOT EXISTS ix_raw_api_responses_source ON raw_api_responses (source); "
        "DROP INDEX IF EXISTS ix_raw_api_responses_source_received; "
        "DROP INDEX IF EXISTS ix_raw_api_responses_source_endpoint_received;"
    ),
)


def upgrade() -> None:
    # SQLite 시험 schema는 ORM 모델(`create_all`)이 만든다(0058과 같다).
    if op.get_bind().dialect.name != "postgresql":
        return
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for statement in DOWNGRADE:
        op.execute(statement)
