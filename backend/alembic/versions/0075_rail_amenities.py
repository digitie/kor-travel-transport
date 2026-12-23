"""역사 편의시설 공개 파일의 확인 이력과 역별 자료."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0075_rail_amenities"
down_revision = "0074_mobility_resume"


def upgrade():
    op.create_table(
        "rail_amenity_files",
        sa.Column("dataset_id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("amenity_code", sa.Text, nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("error", sa.Text),
        sa.Column("rejected_modified_on", sa.Date),
        sa.Column("parser_revision", sa.Integer, nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True)),
        sa.Column("modified_on", sa.Date),
        sa.Column("row_count", sa.Integer),
        sa.Column("unlinked_count", sa.Integer),
        sa.CheckConstraint("outcome IN ('pending', 'stored', 'unchanged', 'error')", name="ck_rail_amenity_file_outcome"),
        sa.CheckConstraint(
            "(collected_at IS NULL) = (modified_on IS NULL) AND (collected_at IS NULL) = (row_count IS NULL)",
            name="ck_rail_amenity_file_collected"),
    )
    op.create_table(
        "rail_amenity_stations",
        sa.Column("dataset_id", sa.Integer, sa.ForeignKey("rail_amenity_files.dataset_id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("operator_name", sa.Text, primary_key=True),
        sa.Column("line_name", sa.Text, primary_key=True),
        sa.Column("station_name", sa.Text, primary_key=True),
        sa.Column("identity_key", sa.String(400)),
        sa.Column("reference_date", sa.Date),
        sa.Column("items_json", postgresql.JSONB, nullable=False),
    )
    op.create_index("ix_rail_amenity_station_identity", "rail_amenity_stations", ["identity_key"])


def downgrade():
    op.drop_table("rail_amenity_stations")
    op.drop_table("rail_amenity_files")
