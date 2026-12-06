"""Public release 0.3.1: every database update since 0.3.0, in one step.

1. Names longer than 50 characters, from versions before that limit, are cut once: runs (name, suite and
   endpoint name), planned tests, suites and endpoints. Suite and endpoint names must stay unique, so a cut
   name that is taken gets " 2", " 3"... This was a check at every start-up before; once cut, nothing
   can make a name that long again (the API refuses it).

Safe on any database: it only changes names that are too long. A new database is made complete by
create_all and only marked as this version (see db.upgrade_schema). Later changes before the 0.3.1
release are added here as more steps.

Revision ID: 0.3.1
Revises: 0.3.0
Created: 2026-12-06
"""

from alembic import op
from sqlalchemy import text

revision = "0.3.1"
down_revision = "0.3.0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    cut_long_names(conn)


# The limit as it was when this update was made (db.NAME_MAX); kept here so this step never changes.
NAME_MAX = 50
NAME_COLUMNS = {
    "runs": ("name", "suite_name", "endpoint_name"),
    "schedules": ("name",),
    "suites": ("name",),
    "endpoints": ("name",),
}
UNIQUE_NAMES = ("suites", "endpoints")


def cut_long_names(conn) -> None:
    for table, columns in NAME_COLUMNS.items():
        taken = set(conn.execute(text(f"SELECT name FROM {table}")).scalars()) if table in UNIQUE_NAMES else set()
        for column in columns:
            too_long = conn.execute(text(f"SELECT id, {column} FROM {table} WHERE length({column}) > {NAME_MAX}"))
            for row_id, name in too_long.all():
                cut = name[:NAME_MAX].rstrip()
                if table in UNIQUE_NAMES:
                    cut = free_name(name, cut, taken)
                    taken.add(cut)
                conn.execute(text(f"UPDATE {table} SET {column} = :cut WHERE id = :id"), {"cut": cut, "id": row_id})


def free_name(name: str, cut: str, taken: set[str]) -> str:
    number = 2
    while cut in taken:
        cut = f"{name[: NAME_MAX - 3].rstrip()} {number}"
        number += 1
    return cut
