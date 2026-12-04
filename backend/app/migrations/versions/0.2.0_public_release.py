"""Public release 0.2.0: every database update since 0.1.0, in one step.

1. Agents: the agent that runs a run, and the agent of a planned test (the agents table is made by
   create_all before this runs).
2. Agents: whether the current key came from the shared AGENT_SIGNUP_TOKEN (SECURE_AGENTS).
3. Agent tools: the endpoint give-up time, and the kubectl / helm / curl tasks of a run.
4. How the pause before a run ended (who pressed Continue or Cancel, or its timer), and the run's own
   give-up time.
5. A random session key per user (the sign-in cookie carries it; a new one signs every session out),
   and the agent's job token of a run.
6. Run numbers are never given out twice (SQLite): the runs table gets AUTOINCREMENT, so deleting the
   newest run no longer hands its number to the next one. PostgreSQL never reuses numbers and is left
   as it is. SQLite cannot add AUTOINCREMENT to a table, so the table is made again with the same
   columns and rows (https://www.sqlite.org/lang_altertable.html#otheralter). upgrade_schema() runs
   updates with foreign keys off; with them on, dropping the old table would delete every run's results.

Revision ID: 0.1.13 (kept: databases of public 0.2.0 carry it)
Revises: 0002
Created: 2026-11-27, merged into one step 2026-12-03
"""

import re
import secrets

from alembic import op
from sqlalchemy import inspect, text

revision = "0.1.13"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    agents(conn)
    agent_shared_key(conn)
    agent_tools(conn)
    pause_end(conn)
    session_keys_and_job_tokens(conn)
    run_numbers_never_reused(conn)


AGENT_COLUMNS = {
    "runs": {
        "agent_id": "INTEGER REFERENCES agents(id) ON DELETE SET NULL",
        "agent_name": "VARCHAR(50) DEFAULT ''",
    },
    "schedules": {"agent_id": "INTEGER REFERENCES agents(id) ON DELETE SET NULL"},
}


def agents(conn) -> None:
    for table, columns in AGENT_COLUMNS.items():
        have = {column["name"] for column in inspect(conn).get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))


def agent_shared_key(conn) -> None:
    have = {column["name"] for column in inspect(conn).get_columns("agents")}
    if "shared_key" not in have:
        conn.execute(text("ALTER TABLE agents ADD COLUMN shared_key BOOLEAN DEFAULT FALSE"))
        conn.execute(text("UPDATE agents SET shared_key = builtin"))


TOOL_COLUMNS = {
    "endpoints": {"give_up_minutes": "INTEGER DEFAULT 1"},
    "runs": {"tasks_before": "JSON", "tasks_after": "JSON", "task_results": "JSON"},
}


def agent_tools(conn) -> None:
    for table, columns in TOOL_COLUMNS.items():
        have = {column["name"] for column in inspect(conn).get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))


PAUSE_COLUMNS = {
    "runs": {
        "pause_end": "VARCHAR(20) DEFAULT ''",
        "pause_ended_at": "TIMESTAMP",
        "pause_ended_by": "VARCHAR(64) DEFAULT ''",
        "give_up_minutes": "INTEGER",
    },
}


def pause_end(conn) -> None:
    for table, columns in PAUSE_COLUMNS.items():
        have = {column["name"] for column in inspect(conn).get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))


SESSION_COLUMNS = {
    "users": {"session_key": "VARCHAR(64) DEFAULT ''"},
    "runs": {"job_token_hash": "VARCHAR(128) DEFAULT ''"},
}


def session_keys_and_job_tokens(conn) -> None:
    for table, columns in SESSION_COLUMNS.items():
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


def run_numbers_never_reused(conn) -> None:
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
    pass  # columns are never removed, and run numbers once given out stay given out
