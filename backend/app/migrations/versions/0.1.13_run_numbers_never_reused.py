"""Run numbers are never given out twice (SQLite): the runs table gets AUTOINCREMENT, so deleting the
newest run no longer hands its number to the next one (an old link, chat or PDF could point to the wrong run).
PostgreSQL never reuses numbers and is left as it is.

SQLite cannot add AUTOINCREMENT to a table, so the table is made again with the same columns and rows
(the steps in https://www.sqlite.org/lang_altertable.html#otheralter). upgrade_schema() runs updates with
foreign keys off; with them on, dropping the old table would delete every run's results.

Revision ID: 0.1.13
Revises: 0007
Created: 2026-11-30
"""

import re

from alembic import op
from sqlalchemy import text

revision = "0.1.13"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "sqlite":
        return
    table_sql = conn.execute(text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'runs'")).scalar()
    if "AUTOINCREMENT" in table_sql.upper():
        return  # a new database: made with it
    if conn.execute(text("PRAGMA foreign_keys")).scalar():
        raise RuntimeError("foreign keys are on: dropping the old runs table would delete every run's results")
    new_sql = rebuilt_table_sql(table_sql)
    index_sqls = conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'runs' AND sql IS NOT NULL")
    ).scalars()
    index_sqls = list(index_sqls)
    conn.execute(text(new_sql))
    conn.execute(text("INSERT INTO runs_new SELECT * FROM runs"))
    conn.execute(text("DROP TABLE runs"))
    conn.execute(text("ALTER TABLE runs_new RENAME TO runs"))
    for index_sql in index_sqls:
        conn.execute(text(index_sql))
    if conn.execute(text("PRAGMA foreign_key_check")).first():
        raise RuntimeError("a stage or result points to a run that is not there after the update")


def rebuilt_table_sql(table_sql: str) -> str:
    """The same CREATE TABLE, named runs_new, with `id ... PRIMARY KEY AUTOINCREMENT`."""
    new_sql, named = re.subn(r"^CREATE TABLE \"?runs\"?", "CREATE TABLE runs_new", table_sql.strip())
    new_sql, with_key = re.subn(
        r"\bid INTEGER NOT NULL", "id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT", new_sql, count=1
    )
    new_sql, old_key = re.subn(r",\s*PRIMARY KEY \(id\)", "", new_sql)
    if (named, with_key, old_key) != (1, 1, 1):
        raise RuntimeError(f"unexpected runs table, not changed: {table_sql}")
    return new_sql


def downgrade() -> None:
    pass  # numbers once given out stay given out
