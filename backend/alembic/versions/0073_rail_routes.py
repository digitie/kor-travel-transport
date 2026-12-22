"""KRIC 도시철도 노선별 역 순서."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0073_rail_routes"
down_revision = "0072_mobility"


def upgrade():
    op.create_table(
        "kric_route_snapshots",
        sa.Column("area_code", sa.Text, primary_key=True),
        sa.Column("line_code", sa.Text, primary_key=True),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True)),
        sa.Column("stops_json", postgresql.JSONB),
        sa.CheckConstraint("outcome IN ('pending', 'stored', 'no_data', 'error')", name="ck_kric_route_outcome"),
        sa.CheckConstraint("(collected_at IS NULL) = (stops_json IS NULL)", name="ck_kric_route_collected"),
    )


def downgrade():
    op.drop_table("kric_route_snapshots")
