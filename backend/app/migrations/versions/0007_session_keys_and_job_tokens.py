"""A random session key per user (the sign-in cookie carries it; a new one signs every session out),
and the hash of a run's job token (kept on the run, so a running test survives an app restart).

Revision ID: 0007
Revises: 0006
Created: 2026-11-30
"""

import secrets

from alembic import op
from sqlalchemy import inspect, text

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

NEW_COLUMNS = {
    "users": {"session_key": "VARCHAR(64) DEFAULT ''"},
    "runs": {"job_token_hash": "VARCHAR(128) DEFAULT ''"},
}


def upgrade() -> None:
    conn = op.get_bind()
    for table, columns in NEW_COLUMNS.items():
        have = {column["name"] for column in inspect(conn).get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
    user_ids = conn.execute(text("SELECT id FROM users WHERE session_key IS NULL OR session_key = ''")).scalars()
    for user_id in list(user_ids):
        conn.execute(
            text("UPDATE users SET session_key = :key WHERE id = :id"),
            {"key": secrets.token_urlsafe(32), "id": user_id},
        )


def downgrade() -> None:
    pass  # columns are never removed
