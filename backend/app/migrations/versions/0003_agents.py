"""Agents: the agent that runs a run, and the agent of a planned test.

The agents table is new, made by create_all before the migrations run.

Revision ID: 0003
Revises: 0002
Created: 2026-11-27
"""

from alembic import op
from sqlalchemy import inspect, text

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

NEW_COLUMNS = {
    "runs": {
        "agent_id": "INTEGER REFERENCES agents(id) ON DELETE SET NULL",
        "agent_name": "VARCHAR(50) DEFAULT ''",
    },
    "schedules": {"agent_id": "INTEGER REFERENCES agents(id) ON DELETE SET NULL"},
}


def upgrade() -> None:
    conn = op.get_bind()
    for table, columns in NEW_COLUMNS.items():
        have = {column["name"] for column in inspect(conn).get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))


def downgrade() -> None:
    pass  # columns are never removed
