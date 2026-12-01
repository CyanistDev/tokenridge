"""Agent tools: the endpoint give-up time, and the kubectl / helm / curl tasks of a run.

The kubeconfigs table is new, made by create_all before the migrations run.

Revision ID: 0005
Revises: 0004
Created: 2026-11-27
"""

from alembic import op
from sqlalchemy import inspect, text

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

NEW_COLUMNS = {
    "endpoints": {"give_up_minutes": "INTEGER DEFAULT 1"},
    "runs": {"tasks_before": "JSON", "tasks_after": "JSON", "task_results": "JSON"},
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
