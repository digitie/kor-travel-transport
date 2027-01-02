"""내 차(현대자동차 블루링크) 연결, 차와 마지막 값, 연결하는 동안의 일회용 값."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0079_my_car"
down_revision = "0078_external_keys"
branch_labels = None
depends_on = None


def _at(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "my_car_connections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("access_token", sa.Text(), nullable=False),
        sa.Column("refresh_token", sa.Text(), nullable=False),
        _at("access_expires_at", nullable=False),
        sa.Column("expired", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("listed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _at("read_at"),
        _at("finished_at"),
        sa.Column("notice", sa.String(16)),
        _at("created_at", nullable=False),
    )
    op.create_table(
        "my_car_vehicles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("connection_id", sa.Uuid(),
                  sa.ForeignKey("my_car_connections.id", ondelete="CASCADE", onupdate="CASCADE"), nullable=False),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("fuel", sa.String(4)),
        sa.Column("range_km", sa.Integer()),
        _at("range_at"),
        sa.Column("odometer_km", sa.Integer()),
        _at("odometer_at"),
        sa.Column("battery_percent", sa.SmallInteger()),
        _at("battery_at"),
        sa.Column("plug", sa.String(8)),
        sa.Column("charging", sa.Boolean()),
        _at("charge_at"),
        sa.Column("warnings", postgresql.JSONB()),
        sa.Column("warnings_unknown", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("failed", postgresql.JSONB(), server_default=sa.text("'[]'"), nullable=False),
    )
    op.create_index("ix_my_car_vehicles_connection_id", "my_car_vehicles", ["connection_id"])
    op.create_table(
        "my_car_grants",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client", sa.String(12), nullable=False),
        sa.Column("code", sa.Text()),
        _at("expires_at", nullable=False),
    )
    op.create_index("ix_my_car_grants_user_id", "my_car_grants", ["user_id"])


def downgrade() -> None:
    # 토큰과 차 정보만 있다. 내리면 사용자는 다시 연결하면 된다.
    op.drop_table("my_car_grants")
    op.drop_table("my_car_vehicles")
    op.drop_table("my_car_connections")
