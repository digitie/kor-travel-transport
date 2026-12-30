"""외부 읽기 키와 사용량. Transport는 DB 소유자와 런타임 역할이 같다."""

from alembic import op

revision = "0078_external_keys"
down_revision = "0077_ev_live_status"
branch_labels = None
depends_on = None

# 공용 public_api_key_upgrade_sql의 발행 시점 SQL을 고정한다.
_SQL = (
    """CREATE SCHEMA transport_keys""",
    """REVOKE ALL ON SCHEMA transport_keys FROM PUBLIC""",
    """CREATE TABLE transport_keys.public_api_keys (
  public_api_key_id uuid PRIMARY KEY,
  key_hash text NOT NULL UNIQUE,
  key_hint text NOT NULL,
  label text,
  state text NOT NULL CHECK (state IN ('active','revoked')),
  created_at timestamptz NOT NULL,
  created_by text,
  revoked_at timestamptz,
  revoked_by text
)""",
    """ALTER TABLE transport_keys.public_api_keys
  ADD COLUMN scopes text[] NOT NULL DEFAULT ARRAY['public:read'],
  ADD COLUMN expires_at timestamptz,
  ADD COLUMN per_minute integer,
  ADD COLUMN per_day integer,
  ADD COLUMN sites text[],
  ADD CONSTRAINT ck_public_api_keys_scopes CHECK (
    array_to_string(scopes, ',', '') ~ '^public:[a-z0-9:._-]{1,57}(,public:[a-z0-9:._-]{1,57})*$'),
  ADD CONSTRAINT ck_public_api_keys_limits CHECK (per_minute > 0 AND per_day > 0)""",
    """CREATE TABLE transport_keys.public_api_keys_counters (
  key_id uuid PRIMARY KEY,
  last_used_at timestamptz NOT NULL,
  day date NOT NULL,
  day_count bigint NOT NULL,
  minute timestamptz NOT NULL,
  minute_count integer NOT NULL
) WITH (fillfactor = 50)""",
    """CREATE TABLE transport_keys.public_api_keys_usage (
  key_id uuid NOT NULL,
  day date NOT NULL,
  operation text NOT NULL,
  requests bigint NOT NULL,
  limited bigint NOT NULL,
  PRIMARY KEY (key_id, day, operation)
) WITH (fillfactor = 80)""",
    """CREATE INDEX public_api_keys_usage_day_idx ON transport_keys.public_api_keys_usage (day)""",
    """CREATE TABLE transport_keys.audit (
  key_id uuid NOT NULL REFERENCES transport_keys.public_api_keys,
  action text NOT NULL CHECK (action IN ('issue','change','revoke')),
  actor text NOT NULL,
  happened_at timestamptz NOT NULL DEFAULT now()
)""",
    """REVOKE ALL ON ALL TABLES IN SCHEMA transport_keys FROM PUBLIC""",
    """GRANT USAGE ON SCHEMA transport_keys TO CURRENT_USER""",
    """GRANT SELECT, INSERT, UPDATE ON transport_keys.public_api_keys TO CURRENT_USER""",
    """GRANT SELECT, INSERT, UPDATE, DELETE ON transport_keys.public_api_keys_counters, transport_keys.public_api_keys_usage TO CURRENT_USER""",
    """GRANT INSERT ON transport_keys.audit TO CURRENT_USER""",
)

def upgrade() -> None:
    for statement in _SQL:
        op.execute(statement)


def downgrade() -> None:
    # 폐기 기록까지 지워 재사용되는 상황을 막는다. 앱 롤백은 스키마를 보존한다.
    if op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT FROM transport_keys.public_api_keys)").scalar():
        raise RuntimeError("발급 기록이 있어 외부 키 표를 내릴 수 없습니다.")
    op.execute("DROP TABLE transport_keys.audit, transport_keys.public_api_keys_usage, "
               "transport_keys.public_api_keys_counters, transport_keys.public_api_keys")
    op.execute("DROP SCHEMA transport_keys")
