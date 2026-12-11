"""7일 시계열 사전집계를 저장하지 않고 읽을 때 칸 표에서 만든다(PARKING-ANALYTICS-PAYLOAD-0063).

근거(odroid 읽기 전용, `kor_travel_geo`의 `pg_stat_statements` transport dbid, 2026-11-17부터): 사전집계 payload UPDATE 74만 4천 회·
평균 10.8 ms·누적 8,018초(호출당 WAL 8 KB). 공항 run마다 범위 58개 × metric 넷(232행) 중 약 172행이 payload를 다시 썼다. 7일 시계열
(1,009칸, JSONB 평균 9 KB TOAST)은 창이 갱신마다 밀리고, 시계열·임계치 인사이트 payload는 `generated_at`을 품어 내용이 같아도 늘 달랐다.

변경:

1. `parking_analytics_airport_slots` — 공항 × 10분 칸 합계(그 칸 값이 있는 주차장의 잔여·점유·전체면 합, 주차장 수). 갱신이 주차장 칸을
   다시 계산한 범위에서 같이 쓴다. 공항 전체 7일 시계열을 읽을 때 주차장 × 칸(ICN 약 1만 행)을 매번 합하지 않고 칸 1,008개만 읽는다.
2. `parking_analytics_rollup_state.synced_at` — 누적 집계를 맞춘 갱신의 생성 시각. 7일 시계열 사전집계 행은 payload에 항목 없이 범위
   정보만 두고, 읽는 쪽이 행을 쓴 시각(`updated_at` — 갱신이 `generated_at`과 같은 값으로 쓴다)이 `synced_at`과 같을 때 칸 표에서 한
   문장으로 항목을 만든다(그 생성 시점의 칸 값과 같다). 시계열·인사이트 payload에서 `generated_at`을 빼고 읽을 때 행을 쓴 시각으로
   채운다 — 내용이 같으면 `payload_digest`로 재기록을 건너뛴다.
3. 전체 재구성 표지 한 행 — 이미 채워진 0062 누적 집계에 공항 칸 합계를 채운다(계산 규칙 변경은 재구성 표지를 넣는다, data-model.md).

파생 표는 0062와 같이 같은 이름이 있으면 먼저 지운다(0063 이전 덤프 복원 뒤 남은 표).

downgrade: 표·열을 지우고, 0062 시절 코드가 읽지 못하는 시계열·인사이트 사전집계 행(항목·`generated_at` 없음)을 지운다 — 다음 공항
갱신이 다시 만들고 그 사이 요청은 원본으로 계산한다.
"""

import sqlalchemy as sa

from alembic import op

revision = "0063_parking_series_from_slots"
down_revision = "0062_parking_analytics_rollup"
branch_labels = None
depends_on = None


def _lock_timeout() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # 갱신이 상태 행을 쥐고 있으면 오래 기다리지 않고 실패한다(배포는 quiesce 뒤 다시 실행).
        op.execute("SET LOCAL lock_timeout = '10s'")


def upgrade() -> None:
    _lock_timeout()
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TABLE IF EXISTS parking_analytics_airport_slots")
    op.create_table(
        "parking_analytics_airport_slots",
        sa.Column("airport_id", sa.Integer(), sa.ForeignKey("airports.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("slot_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("available_sum", sa.BigInteger(), nullable=False),
        sa.Column("occupied_sum", sa.BigInteger(), nullable=False),
        sa.Column("total_sum", sa.BigInteger(), nullable=False),
        sa.Column("lot_count", sa.Integer(), nullable=False),
    )
    op.add_column("parking_analytics_rollup_state", sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("INSERT INTO parking_analytics_dirty (parking_lot_id) SELECT NULL WHERE NOT EXISTS "
               "(SELECT 1 FROM parking_analytics_dirty WHERE parking_lot_id IS NULL)")


def downgrade() -> None:
    _lock_timeout()
    op.execute("DELETE FROM analytics_caches WHERE metric IN ('timeseries', 'threshold_insights')")
    op.drop_column("parking_analytics_rollup_state", "synced_at")
    op.drop_table("parking_analytics_airport_slots")
