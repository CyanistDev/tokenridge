"""Columns that older versions of the app did not have (was db.upgrade_schema before Alembic).

Safe on any database: it only adds what is missing, so a new database (made complete by
create_all) gets nothing, and a database of an older version gets its missing columns.

Revision ID: 0001
Revises:
Created: 2026-11-24
"""

from alembic import op
from sqlalchemy import inspect, text

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

NEW_COLUMNS = {
    "users": {
        "source": "VARCHAR(8) DEFAULT 'local'",
        "sso_subject": "VARCHAR(300) DEFAULT ''",
        "display_name": "VARCHAR(200) DEFAULT ''",
        "email": "VARCHAR(200) DEFAULT ''",
        "sso_groups": "JSON",
        "last_login_at": "TIMESTAMP",
        "created_at": "TIMESTAMP",
    },
    "suites": {
        "created_by": "VARCHAR(64) DEFAULT ''",
        "locked": "BOOLEAN DEFAULT FALSE",
    },
    "runs": {
        "variant": "VARCHAR(80) DEFAULT ''",
        "group_id": "INTEGER",
        "pause_after": "BOOLEAN DEFAULT FALSE",
        "paused_at": "TIMESTAMP",
        "pause_minutes": "INTEGER",
        "pause_name": "VARCHAR(30) DEFAULT ''",
        "entry_fields": "JSON",
        "continue_on_failure": "BOOLEAN DEFAULT FALSE",
    },
    "schedules": {
        "entries": "JSON",
        "cron": "VARCHAR(120) DEFAULT ''",
    },
}


def upgrade() -> None:
    conn = op.get_bind()
    existing = inspect(conn)
    # Encrypted API keys are longer than the old 500-character column (SQLite has no limit).
    if conn.dialect.name != "sqlite":
        api_key = next(c for c in existing.get_columns("endpoints") if c["name"] == "api_key")
        if getattr(api_key["type"], "length", None):
            conn.execute(text("ALTER TABLE endpoints ALTER COLUMN api_key TYPE TEXT"))
    for table, columns in NEW_COLUMNS.items():
        have = {column["name"] for column in existing.get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))


def downgrade() -> None:
    pass  # columns are never removed
