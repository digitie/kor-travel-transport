"""수집 화면의 표 세 개: 바꾼 수집 주기, 실행이 쓴 자원, 실시간 화면을 보는 중인지.

열은 공용(`kortravelcommon.schedule_settings`, `collection_load`)이 정한다. 내리면 화면에서 바꾼 주기와 부하 기록이 지워지고 수집은 코드의 기본 주기로 돈다.

Revision ID: 0076_collection_schedules
Revises: 0075_rail_amenities
"""

from alembic import op

revision = "0076_collection_schedules"
down_revision = "0075_rail_amenities"
branch_labels = None
depends_on = None

_TABLES = (
    """CREATE TABLE dagster_schedule_settings (
        schedule_name varchar(200) PRIMARY KEY,
        cron varchar(120),
        base_cron varchar(500) NOT NULL,
        revision integer NOT NULL,
        applied_cron varchar(500),
        applied_revision integer,
        applied_at timestamptz,
        updated_at timestamptz NOT NULL DEFAULT now(),
        updated_by varchar(200) NOT NULL,
        reason varchar(500) NOT NULL,
        CONSTRAINT dagster_schedule_settings_revision_check CHECK (revision >= 1),
        CONSTRAINT dagster_schedule_settings_applied_revision_check CHECK (applied_revision IS NULL OR applied_revision <= revision),
        CONSTRAINT dagster_schedule_settings_applied_shape_check CHECK (
            (applied_revision IS NULL) = (applied_at IS NULL) AND (applied_revision IS NULL) = (applied_cron IS NULL))
    )""",
    """CREATE TABLE collection_run_load (
        run_id varchar(36) PRIMARY KEY,
        job_name varchar(200) NOT NULL,
        started_at timestamptz NOT NULL,
        sampled_at timestamptz NOT NULL,
        finished boolean NOT NULL,
        samples integer NOT NULL,
        cpu_seconds double precision NOT NULL,
        peak_rss_bytes bigint NOT NULL,
        read_bytes bigint NOT NULL,
        write_bytes bigint NOT NULL,
        db_active_seconds double precision NOT NULL,
        db_lock_seconds double precision NOT NULL,
        db_read_bytes bigint NOT NULL,
        db_wal_bytes bigint NOT NULL,
        now_cpu_cores double precision NOT NULL,
        now_rss_bytes bigint NOT NULL,
        now_read_per_second double precision NOT NULL,
        now_write_per_second double precision NOT NULL,
        now_db_sessions integer NOT NULL,
        now_db_active integer NOT NULL,
        now_db_waiting integer NOT NULL
    )""",
    "CREATE INDEX collection_run_load_job_idx ON collection_run_load (job_name, started_at)",
    "CREATE INDEX collection_run_load_started_idx ON collection_run_load (started_at)",
    """CREATE TABLE collection_run_load_watch (
        id smallint PRIMARY KEY,
        until timestamptz NOT NULL,
        CONSTRAINT collection_run_load_watch_one_row_check CHECK (id = 1)
    )""",
)


def upgrade() -> None:
    for statement in _TABLES:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE collection_run_load_watch, collection_run_load, dagster_schedule_settings")
