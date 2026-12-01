"""Agents: whether the current key came from the shared AGENT_SIGNUP_TOKEN (SECURE_AGENTS).

Until now only the built-in agent signed up with that token.

Revision ID: 0004
Revises: 0003
Created: 2026-11-27
"""

from alembic import op
from sqlalchemy import inspect, text

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    have = {column["name"] for column in inspect(conn).get_columns("agents")}
    if "shared_key" not in have:
        conn.execute(text("ALTER TABLE agents ADD COLUMN shared_key BOOLEAN DEFAULT FALSE"))
        conn.execute(text("UPDATE agents SET shared_key = builtin"))


def downgrade() -> None:
    pass  # columns are never removed
