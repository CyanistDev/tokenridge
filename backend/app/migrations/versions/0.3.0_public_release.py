"""Public release 0.3.0: every database update since 0.2.0, in one step.

1. Pictures on prompts: the prompt sets' list of picture ids per prompt (the pictures' own table,
   prompt_images, and the audit log's table are new and made by create_all before this runs). Existing
   sets get [] (no pictures), as a new database has it: an added column starts empty otherwise.
2. Indexes for lookups that read whole tables (review of 2026-11-29): request results and server readings
   by stage, runs by set and by finish time.
3. Columns that earlier updates added as "may be empty" become required, as on a new database (endpoint
   give-up time, the run's agent name, job token, pause end and who ended it, the user's session key, the
   prompt sets' pictures). Empty rows get the value a new row gets first. SQLite cannot change a column,
   so those tables are made again with the same rows, indexes and run numbers; PostgreSQL changes the
   columns in place.

Safe on any database: it only adds what is missing. A new database is made complete by create_all and
only marked as this version (see db.upgrade_schema). Later changes before the 0.3.0 release are added
here as more steps.

Revision ID: 0.3.0
Revises: 0.1.13
Created: 2026-12-03
"""

import re
import secrets

from alembic import op
from sqlalchemy import inspect, text

revision = "0.3.0"
down_revision = "0.1.13"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    prompt_set_pictures(conn)
    lookup_indexes(conn)
    required_like_a_new_database(conn)


PICTURE_COLUMNS = {"prompt_sets": {"prompt_images": "JSON"}}


def prompt_set_pictures(conn) -> None:
    for table, columns in PICTURE_COLUMNS.items():
        have = {column["name"] for column in inspect(conn).get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
            conn.execute(text(f"UPDATE {table} SET {name} = '[]' WHERE {name} IS NULL"))


# Names as SQLAlchemy gives them to index=True columns, so a new database has the same ones.
LOOKUP_INDEXES = {
    "ix_request_results_stage_id": ("request_results", "stage_id"),
    "ix_metric_samples_stage_id": ("metric_samples", "stage_id"),
    "ix_runs_group_id": ("runs", "group_id"),
    "ix_runs_finished_at": ("runs", "finished_at"),
}


def lookup_indexes(conn) -> None:
    for name, (table, column) in LOOKUP_INDEXES.items():
        have = {index["name"] for index in inspect(conn).get_indexes(table)}
        if name not in have:
            conn.execute(text(f"CREATE INDEX {name} ON {table} ({column})"))


# Columns that earlier updates added as "may be empty", while a new database has them as required
# (owner, 2026-12-04). Empty rows first get the value a new row gets; session keys a random one each.
REQUIRED_COLUMNS = {
    "endpoints": {"give_up_minutes": "1"},
    "runs": {"agent_name": "''", "job_token_hash": "''", "pause_end": "''", "pause_ended_by": "''"},
    "users": {"session_key": None},
    "prompt_sets": {"prompt_images": "'[]'"},
}


def required_like_a_new_database(conn) -> None:
    for table, columns in REQUIRED_COLUMNS.items():
        optional = [c["name"] for c in inspect(conn).get_columns(table) if c["name"] in columns and c["nullable"]]
        if not optional:
            continue  # a new database, or already done
        for name in optional:
            fill_empty_rows(conn, table, name, columns[name])
        if conn.dialect.name == "sqlite":
            remake_sqlite_table_with_required(conn, table, optional)
        else:
            for name in optional:
                conn.execute(text(f"ALTER TABLE {table} ALTER COLUMN {name} SET NOT NULL"))


def fill_empty_rows(conn, table: str, name: str, value: str | None) -> None:
    if value is not None:
        conn.execute(text(f"UPDATE {table} SET {name} = {value} WHERE {name} IS NULL"))
        return
    row_ids = list(conn.execute(text(f"SELECT id FROM {table} WHERE {name} IS NULL")).scalars())
    for row_id in row_ids:
        conn.execute(
            text(f"UPDATE {table} SET {name} = :value WHERE id = :id"),
            {"value": secrets.token_urlsafe(32), "id": row_id},
        )


def remake_sqlite_table_with_required(conn, table: str, names: list[str]) -> None:
    """SQLite cannot change a column, so the table is made again with the same rows, indexes and run
    numbers (https://www.sqlite.org/lang_altertable.html#otheralter). upgrade_schema() runs updates with
    foreign keys off; with them on, dropping the old table would delete every row pointing to it."""
    if conn.execute(text("PRAGMA foreign_keys")).scalar():
        raise RuntimeError(f"foreign keys are on: dropping the old {table} table would delete rows pointing to it")
    table_sql = conn.execute(text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"), {"t": table})
    new_sql = required_columns_sql(table_sql.scalar(), table, names)
    index_sqls = list(
        conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :t AND sql IS NOT NULL"),
            {"t": table},
        ).scalars()
    )
    last_number = last_given_number(conn, table)
    conn.execute(text(new_sql))
    conn.execute(text(f"INSERT INTO {table}_new SELECT * FROM {table}"))
    conn.execute(text(f"DROP TABLE {table}"))
    conn.execute(text(f"ALTER TABLE {table}_new RENAME TO {table}"))
    for index_sql in index_sqls:
        conn.execute(text(index_sql))
    if last_number is not None:  # a deleted newest run keeps its number given out
        now = last_given_number(conn, table) or 0
        conn.execute(text("DELETE FROM sqlite_sequence WHERE name = :t"), {"t": table})
        conn.execute(
            text("INSERT INTO sqlite_sequence (name, seq) VALUES (:t, :n)"), {"t": table, "n": max(now, last_number)}
        )
    if conn.execute(text("PRAGMA foreign_key_check")).first():
        raise RuntimeError(f"a row points to a {table} row that is not there after the update")


def last_given_number(conn, table: str) -> int | None:
    if not conn.execute(text("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'")).first():
        return None
    return conn.execute(text("SELECT seq FROM sqlite_sequence WHERE name = :t"), {"t": table}).scalar()


def required_columns_sql(table_sql: str, table: str, names: list[str]) -> str:
    """The same CREATE TABLE, named <table>_new, with NOT NULL added to the given columns."""
    head, body = table_sql.strip().split("(", 1)
    if not re.fullmatch(rf'CREATE TABLE "?{table}"?\s*', head) or not body.endswith(")"):
        raise RuntimeError(f"unexpected {table} table, not changed: {table_sql}")
    parts = top_level_parts(body[:-1])
    for name in names:
        found = [i for i, part in enumerate(parts) if re.match(rf'\s*"?{name}"?\s', part)]
        if len(found) != 1:
            raise RuntimeError(f"column {name} not found once in the {table} table, not changed: {table_sql}")
        if "NOT NULL" not in parts[found[0]].upper():
            parts[found[0]] = parts[found[0]].rstrip() + " NOT NULL"
    return f"CREATE TABLE {table}_new (" + ",".join(parts) + ")"


def top_level_parts(body: str) -> list[str]:
    """Splits a column list at commas that are not inside brackets or quotes."""
    parts, depth, quote, start = [], 0, "", 0
    for i, char in enumerate(body):
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(body[start:i])
            start = i + 1
    parts.append(body[start:])
    return parts


def downgrade() -> None:
    pass  # columns are never removed
