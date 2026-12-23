"""교통 자료 수집의 이어받기 저장본, 공급자 일일 호출 수, 배마다 갱신하는 여객선 제원."""

import sqlalchemy as sa

from alembic import op

revision = "0074_mobility_resume"
down_revision = "0073_rail_routes"


def upgrade():
    op.create_table(
        "mobility_checkpoints",
        sa.Column("dataset", sa.String(20), primary_key=True),
        sa.Column("stage", sa.String(20), primary_key=True),
        sa.Column("item", sa.String(200), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON, nullable=False),
    )
    op.create_table(
        "provider_daily_calls",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("operation", sa.String(80), primary_key=True),
        sa.Column("calls", sa.Integer, nullable=False),
    )
    op.create_table(
        "ferry_vessel_specs",
        sa.Column("vessel_code", sa.String(40), primary_key=True),
        sa.Column("vessel_name", sa.String(200), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True)),
        sa.Column("failures", sa.Integer, nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True)),
        sa.Column("payload", sa.JSON(none_as_null=True)),
        sa.CheckConstraint("(payload IS NULL) = (collected_at IS NULL)", name="ck_ferry_vessel_specs_collected"),
    )


def downgrade():
    op.drop_table("ferry_vessel_specs")
    op.drop_table("provider_daily_calls")
    op.drop_table("mobility_checkpoints")
