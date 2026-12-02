"""수집 실행에 필드 채움률 보고서를 남긴다(2026-12-02 휴게소 필드 이름 변경 사고 방어).

`collection_runs.field_completeness`(JSON/JSONB, nullable)는 그 실행이 저장한 배치의 필드별 non-null 비율·판정·다음 기준선을
원천별로 담는다(`app/services/field_completeness.py`). 기존 행은 NULL로 남고 첫 실행부터 기준선이 생긴다.

nullable 열 추가는 PostgreSQL에서 표를 다시 쓰지 않지만 짧은 AccessExclusive 잠금이 필요하다. 수집 run이 표를 쥐고 있으면
`lock_timeout` 2초로 실패하고 transaction째 되돌아가므로(부분 적용 없음) Dagster drain 뒤 migrate를 다시 돌린다(0048과 같다).
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0052_run_field_completeness"
down_revision = "0051_rest_area_food"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '2s'")
        op.execute("SET LOCAL statement_timeout = '120s'")
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    op.add_column("collection_runs", sa.Column("field_completeness", json_type, nullable=True))


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '2s'")
        op.execute("SET LOCAL statement_timeout = '120s'")
    op.drop_column("collection_runs", "field_completeness")
