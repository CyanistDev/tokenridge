"""How the pause before a run ended (who pressed Continue or Cancel, or its timer), and the run's own
give-up time (it was on the endpoint).

Revision ID: 0006
Revises: 0005
Created: 2026-11-29
"""

from alembic import op
from sqlalchemy import inspect, text

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

NEW_COLUMNS = {
    "runs": {
        "pause_end": "VARCHAR(20) DEFAULT ''",
        "pause_ended_at": "TIMESTAMP",
        "pause_ended_by": "VARCHAR(64) DEFAULT ''",
        "give_up_minutes": "INTEGER",
    },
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
