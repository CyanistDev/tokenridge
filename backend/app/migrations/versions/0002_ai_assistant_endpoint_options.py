"""Endpoint options of the AI assistant: "Default for the AI assistant" and "AI assistant only".

The chat tables (ai_chats, ai_messages) are new tables, made by create_all before the migrations run.

Revision ID: 0002
Revises: 0001
Created: 2026-11-25
"""

from alembic import op
from sqlalchemy import inspect, text

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

NEW_COLUMNS = {"ai_default": "BOOLEAN DEFAULT FALSE", "ai_only": "BOOLEAN DEFAULT FALSE"}


def upgrade() -> None:
    conn = op.get_bind()
    have = {column["name"] for column in inspect(conn).get_columns("endpoints")}
    for name, sql_type in NEW_COLUMNS.items():
        if name not in have:
            conn.execute(text(f"ALTER TABLE endpoints ADD COLUMN {name} {sql_type}"))


def downgrade() -> None:
    pass  # columns are never removed
