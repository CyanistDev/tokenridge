"""Public release 0.1.0: every database update up to it, in one step.

1. Columns that versions before Alembic did not have (was db.upgrade_schema).
2. Endpoint options of the AI assistant: "Default for the AI assistant" and "AI assistant only".

Safe on any database: it only adds what is missing. A new database is made complete by create_all
and only marked as this version (see db.upgrade_schema).

Revision ID: 0002 (kept: databases of public 0.1.0 carry it)
Revises:
Created: 2026-11-24, merged into one step 2026-12-03
"""

from alembic import op
from sqlalchemy import inspect, text

revision = "0002"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    columns_of_older_versions(conn)
    ai_assistant_endpoint_options(conn)


OLDER_COLUMNS = {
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


def columns_of_older_versions(conn) -> None:
    existing = inspect(conn)
    # Encrypted API keys are longer than the old 500-character column (SQLite has no limit).
    if conn.dialect.name != "sqlite":
        api_key = next(c for c in existing.get_columns("endpoints") if c["name"] == "api_key")
        if getattr(api_key["type"], "length", None):
            conn.execute(text("ALTER TABLE endpoints ALTER COLUMN api_key TYPE TEXT"))
    for table, columns in OLDER_COLUMNS.items():
        have = {column["name"] for column in existing.get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))


AI_COLUMNS = {"ai_default": "BOOLEAN DEFAULT FALSE", "ai_only": "BOOLEAN DEFAULT FALSE"}


def ai_assistant_endpoint_options(conn) -> None:
    have = {column["name"] for column in inspect(conn).get_columns("endpoints")}
    for name, sql_type in AI_COLUMNS.items():
        if name not in have:
            conn.execute(text(f"ALTER TABLE endpoints ADD COLUMN {name} {sql_type}"))


def downgrade() -> None:
    pass  # columns are never removed
