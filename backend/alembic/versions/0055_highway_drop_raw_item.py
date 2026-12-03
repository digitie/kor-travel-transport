"""고속도로 관측 행의 항목 원본 `raw_item_json`을 지운다(2026-12-04 odroid 실측).

근거(odroid 공용 PostgreSQL 18.6 `kor_travel_transport`, 읽기 전용 조회):

* `highway_traffic_snapshots` 표본(0.05%, 17,862행) 평균 행 743바이트 중 `raw_item_json`이 580바이트(78%)다. 행이 2 KB보다
  작아 TOAST·압축 없이 heap에 그대로 들어가므로 heap 26 GB 중 약 20 GB가 이 열이다.
* 같은 원본이 이미 실행마다 `raw_api_responses`에 있다: 고속도로 원천 저장은 응답 항목 전체(`items`, 같은
  `_provider_json(item)`)를 그 실행의 `raw_api_responses.body_text`에 쓰고, 같은 transaction에서 관측 행을 쓴다.
  `krex_traffic_flow` 응답 6,526개(2026-10-14~)가 TOAST 압축으로 1.28 GB다 — 관측 행의 같은 원본(약 20 GB)의 1/16.
* 코드는 이 열을 읽지 않는다(공개 `/transport/highways/traffic`도 typed 열만 내보낸다).

`DROP COLUMN`은 카탈로그만 바꾼다(ACCESS EXCLUSIVE 순간, 표를 다시 쓰지 않는다). 기존 행의 공간은 그대로 남고 새 행·새
판(UPDATE)부터 이 열 없이(NULL 비트) 쓴다. 기존 공간은 보존 정리(0056 분할)가 오래된 행을 통째로 지울 때 돌려받는다.

downgrade는 빈 열을 되살린다(`ADD COLUMN ... NULL`, 즉시). 지운 값은 돌아오지 않는다(원본은 `raw_api_responses`에 있다).
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0055_highway_drop_raw_item"
down_revision = "0054_highway_uq_time_first"
branch_labels = None
depends_on = None

TABLE = "highway_traffic_snapshots"
COLUMN = "raw_item_json"
#: 수집 store·통계 집계 transaction을 기다리는 상한. 넘기면 실패하고 재실행하면 된다.
LOCK_TIMEOUT = "60s"


def _postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if not _postgresql():
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
        return
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {COLUMN}")


def downgrade() -> None:
    if not _postgresql():
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(sa.Column(COLUMN, sa.JSON(), nullable=True))
        return
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.add_column(TABLE, sa.Column(COLUMN, postgresql.JSONB(astext_type=sa.Text()), nullable=True), if_not_exists=True)
