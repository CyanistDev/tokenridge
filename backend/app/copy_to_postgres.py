"""Move an install already in use from SQLite to a new, empty PostgreSQL database: everything is copied and
checked, or nothing is saved.

Run it with the app and every agent stopped (the steps are in the README, "Move from SQLite to PostgreSQL"):
    docker compose run --rm --no-deps tokenridge python -m app.copy_to_postgres
It reads DATA_DIR/tokenridge.db, opened read-only (the file is never changed), and writes to DATABASE_URL.
Undo: remove DATABASE_URL again; the SQLite data is still there as it was.

What it prints never holds a stored value, the database address or its password: only table and column
names, counts and fixed texts (database error texts can hold values, so they are never shown).
"""

import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import JSON, Integer, MetaData, String, Table, Text, cast, create_engine, func, insert, inspect, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.types import Boolean, Float, TypeDecorator

from .db import Base, EncryptedText, migration_versions

BATCH = 200  # rows read and written at a time, so large prompt sets do not fill the memory
# Columns that old versions could leave empty and that are required now: the copy fills in this value.
EMPTY_VALUES = {("users", "sso_groups"): "[]", ("schedules", "entries"): "[]", ("prompt_sets", "prompt_images"): "[]"}
# SQLite's own bookkeeping, made again by the copy itself (the version) or by PostgreSQL (the next IDs).
BOOKKEEPING = {"alembic_version", "sqlite_sequence"}
INT_MIN, INT_MAX = -(2**31), 2**31 - 1
DONE = "Copied and checked. Start the app and check it before starting the agents. Keep the SQLite file and keys."


class CopyRefused(Exception):
    """The copy did not start or was not saved. Its text is safe to show."""


class StoredJson(TypeDecorator):
    """A JSON column copied as the exact text it is stored as, so an empty value and JSON null stay
    different and nothing is re-written. PostgreSQL needs the text cast to JSON on the way in, and
    back to text on the way out (its driver would read it as Python objects)."""

    impl = Text
    cache_ok = True

    def bind_expression(self, bindvalue):
        return cast(bindvalue, JSON)

    def column_expression(self, column):
        return cast(column, Text)


@dataclass
class CopyResult:
    rows: dict[str, int] = field(default_factory=dict)  # copied rows per table
    notes: list[str] = field(default_factory=list)  # tables and columns the app does not use (not copied)


# ---- the tables, with values as they are stored


def stored_tables(dialect: str) -> MetaData:
    """Copies of the app's tables that read and write values exactly as stored: secrets stay encrypted
    (EncryptedText never opens them) and JSON stays text. `dialect` is the database the tables are used on."""
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        copy = table.to_metadata(metadata)
        for column in copy.columns:
            if isinstance(column.type, EncryptedText):
                column.type = Text()
            elif isinstance(column.type, JSON):
                column.type = StoredJson() if dialect == "postgresql" else Text()
    return metadata


def with_empty_values(table: str, row: dict) -> dict:
    for (table_name, column), value in EMPTY_VALUES.items():
        if table_name == table and row.get(column) is None:
            row[column] = value
    return row


def fingerprint(connection: Connection, table: Table) -> tuple[int, str]:
    """The row count and a SHA-256 fingerprint of every value, the same whatever order the rows come in
    (each row's hash is added up, modulo 2**256). The known empty values count as filled in."""
    count, total = 0, 0
    result = connection.execute(select(table).execution_options(yield_per=BATCH))
    for part in result.partitions():
        for row in part:
            values = with_empty_values(table.name, dict(row._mapping))
            digest = hashlib.sha256(repr(tuple(values[c.name] for c in table.columns)).encode()).digest()
            total = (total + int.from_bytes(digest)) % 2**256
            count += 1
    return count, f"{total:064x}"


# ---- the SQLite side


def open_source(path: Path) -> Engine:
    """The SQLite file, read-only: SQLite refuses every change, and a missing file is not made."""
    if not path.is_file():
        raise CopyRefused(f"No SQLite data at {path}. Run this in the app's container, with its data volume.")
    return create_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")


def check_source(connection: Connection) -> list[str]:
    """Refuse data that PostgreSQL would not take, naming every problem (never a value). Returns notes
    about tables and columns the app does not use."""
    version, head = migration_versions(connection)
    if version != head:
        raise CopyRefused("Start this version once on SQLite, then stop it and try again.")
    running = connection.execute(
        select(func.count())
        .select_from(Base.metadata.tables["runs"])
        .where(Base.metadata.tables["runs"].c.status == "running")
    ).scalar()
    if running:
        raise CopyRefused(
            "A test is still marked as running. Start the app on SQLite, let it finish, then stop the app and try again."
        )
    notes = unused_parts(connection)
    problems = []
    for table in Base.metadata.sorted_tables:
        problems += broken_links(connection, table)
        for column in table.columns:
            problems += column_problems(connection, table, column)
    if problems:
        raise CopyRefused("Nothing was copied. Fix these first:\n- " + "\n- ".join(problems))
    return notes


def unused_parts(connection: Connection) -> list[str]:
    found = inspect(connection)
    notes = []
    for name in sorted(set(found.get_table_names()) - set(Base.metadata.tables) - BOOKKEEPING):
        notes.append(f"Not copied: table {name} (the app does not use it).")
    for name, table in Base.metadata.tables.items():
        stored = {column["name"] for column in found.get_columns(name)}
        for column in sorted(stored - set(table.columns.keys())):
            notes.append(f"Not copied: column {name}.{column} (the app does not use it).")
        if set(table.columns.keys()) - stored:
            raise CopyRefused("Start this version once on SQLite, then stop it and try again.")
    return notes


def count(connection: Connection, sql: str) -> int:
    return connection.exec_driver_sql(sql).scalar() or 0


def broken_links(connection: Connection, table: Table) -> list[str]:
    q = connection.dialect.identifier_preparer.quote
    problems = []
    for key in table.foreign_keys:
        child, parent = key.parent, key.column
        broken = count(
            connection,
            f"SELECT count(*) FROM {q(table.name)} AS c WHERE c.{q(child.name)} IS NOT NULL AND NOT EXISTS "
            f"(SELECT 1 FROM {q(parent.table.name)} AS p WHERE p.{q(parent.name)} = c.{q(child.name)})",
        )
        if broken:
            problems.append(f"{table.name}: {broken} rows point to something that no longer exists")
    return problems


def column_rules(table: Table, column, q) -> list[tuple[str, str]]:
    """(SQL condition that finds bad values, the problem's name) for this column's kind."""
    name, kind = q(column.name), column.type
    rules = []
    if not column.nullable and (table.name, column.name) not in EMPTY_VALUES:
        rules.append((f"{name} IS NULL", "empty values"))
    if isinstance(kind, (String, Text, EncryptedText, JSON)):
        rules.append((f"instr(CAST({name} AS TEXT), char(0)) > 0", "values with a NUL character"))
    if isinstance(kind, String) and kind.length:
        rules.append((f"length({name}) > {kind.length}", f"texts longer than {kind.length}"))
    if isinstance(kind, Integer):
        out_of_range = f"typeof({name}) != 'integer' OR {name} < {INT_MIN} OR {name} > {INT_MAX}"
        rules.append((f"({out_of_range})", "numbers PostgreSQL cannot store"))
    if isinstance(kind, Float):
        rules.append((f"typeof({name}) NOT IN ('integer', 'real')", "numbers PostgreSQL cannot store"))
    if isinstance(kind, Boolean):
        rules.append((f"{name} NOT IN (0, 1)", "values that are not true or false"))
    return rules


def column_problems(connection: Connection, table: Table, column) -> list[str]:
    q = connection.dialect.identifier_preparer.quote
    problems = []
    for condition, problem in column_rules(table, column, q):
        # "IS NULL" finds empty values; every other rule looks at filled-in values only.
        filled = "" if condition.endswith("IS NULL") else f"{q(column.name)} IS NOT NULL AND "
        found = count(connection, f"SELECT count(*) FROM {q(table.name)} WHERE {filled}{condition}")
        if found:
            problems.append(f"{table.name}.{column.name}: {found} {problem}")
    if isinstance(column.type, JSON) and (bad := invalid_json(connection, table.name, column.name)):
        problems.append(f"{table.name}.{column.name}: {bad} invalid JSON values")
    return problems


def refuse_constant(_name: str):
    raise ValueError  # NaN and Infinity: Python writes them, PostgreSQL's JSON does not take them


def invalid_json(connection: Connection, table: str, column: str) -> int:
    q = connection.dialect.identifier_preparer.quote
    bad = 0
    result = connection.exec_driver_sql(f"SELECT {q(column)} FROM {q(table)} WHERE {q(column)} IS NOT NULL")
    while rows := result.fetchmany(BATCH):
        for (value,) in rows:
            try:
                json.loads(value, parse_constant=refuse_constant)
            except (ValueError, TypeError):
                bad += 1
    return bad


def sqlite_next_ids(connection: Connection) -> dict[str, int]:
    """SQLite's own counter for tables made with AUTOINCREMENT (runs): numbers of deleted rows are never
    given out again, so PostgreSQL must start after the counter, not after the highest row left."""
    # SQLAlchemy's table list leaves out SQLite's own tables, so ask SQLite itself.
    if not count(connection, "SELECT count(*) FROM sqlite_master WHERE name = 'sqlite_sequence'"):
        return {}
    return dict(connection.exec_driver_sql("SELECT name, seq FROM sqlite_sequence").all())


def data_version(connection: Connection) -> int:
    """Changes whenever another connection saves a change to the file."""
    return connection.exec_driver_sql("PRAGMA data_version").scalar()


# ---- the copy


def copy_all(source: Engine, target: Engine) -> CopyResult:
    """Check the SQLite data, copy it into the empty PostgreSQL database in one transaction, compare both
    sides and save only when everything matches. Raises CopyRefused (PostgreSQL then has no tables)."""
    with source.connect() as reader:
        # 1. One read transaction on one connection, so every table is read from the same moment.
        before = data_version(reader)
        reader.exec_driver_sql("BEGIN")  # Python's sqlite3 starts no transaction for reads by itself
        result = CopyResult(notes=check_source(reader))
        next_ids = sqlite_next_ids(reader)
        with target.connect() as writer:
            saving = writer.begin()
            try:
                copy_into(reader, writer, result, next_ids)
                # 7. Nothing may have changed in SQLite meanwhile.
                reader.rollback()
                if data_version(reader) != before:
                    raise CopyRefused(
                        "The SQLite data changed during the copy. Stop the app and try again. Nothing was saved."
                    )
            except BaseException:
                saving.rollback()
                raise
            # 8. Save.
            try:
                saving.commit()
            except SQLAlchemyError:
                raise CopyRefused(
                    "The connection was lost while saving, so it is not known whether the data was saved. "
                    "Make a new, empty PostgreSQL database and try again."
                ) from None
    return result


def copy_into(reader: Connection, writer: Connection, result: CopyResult, next_ids: dict[str, int]) -> None:
    from alembic import command
    from alembic.config import Config

    from .db import MIGRATIONS

    step = "the start"
    try:
        # 2. Only into a database nobody uses yet.
        if inspect(writer).get_table_names():
            raise CopyRefused("The PostgreSQL database is not empty. Make a new, empty one and try again.")
        # 3. The app's own tables, marked as the newest database version.
        Base.metadata.create_all(writer)
        config = Config()
        config.set_main_option("script_location", str(MIGRATIONS))
        config.attributes["connection"] = writer
        command.stamp(config, "head")
        # 4. The rows, as stored.
        source_tables, target_tables = stored_tables("sqlite"), stored_tables("postgresql")
        for table in source_tables.sorted_tables:
            step = table.name
            result.rows[table.name] = copy_table(reader, writer, table, target_tables.tables[table.name])
        # 5. New rows get IDs after the copied ones.
        step = "the next IDs"
        for table in target_tables.sorted_tables:
            set_next_id(writer, table, next_ids.get(table.name, 0))
        # 6. Both sides must match.
        for table in source_tables.sorted_tables:
            step = table.name
            if fingerprint(reader, table) != fingerprint(writer, target_tables.tables[table.name]):
                raise CopyRefused(f"{table.name}: the copy does not match. Nothing was saved.")
    except DBAPIError:
        raise CopyRefused(f"PostgreSQL refused the copy at {step}. Nothing was saved.") from None


def copy_table(reader: Connection, writer: Connection, source: Table, target: Table) -> int:
    copied = 0
    rows = reader.execute(select(source).execution_options(yield_per=BATCH))
    for part in rows.partitions():
        writer.execute(insert(target), [with_empty_values(source.name, dict(row._mapping)) for row in part])
        copied += len(part)
    return copied


def set_next_id(writer: Connection, table: Table, sqlite_counter: int) -> None:
    if "id" not in table.columns or not isinstance(table.c.id.type, Integer) or not table.c.id.primary_key:
        return
    highest = max(writer.execute(select(func.max(table.c.id))).scalar() or 0, sqlite_counter)
    if highest:
        quoted = writer.dialect.identifier_preparer.quote(table.name)
        writer.execute(select(func.setval(func.pg_get_serial_sequence(quoted, "id"), highest)))


# ---- the command


def main() -> int:
    from .config import DATA_DIR, DATABASE_URL

    if not DATABASE_URL.startswith("postgresql"):
        print("Set DATABASE_URL to the new PostgreSQL database first.", file=sys.stderr)
        return 2
    try:
        source = open_source(DATA_DIR / "tokenridge.db")
        target = create_engine(DATABASE_URL, hide_parameters=True)
        try:
            target.connect().close()
        except Exception:
            raise CopyRefused("Cannot connect to PostgreSQL. Check DATABASE_URL. Nothing was saved.") from None
        result = copy_all(source, target)
    except CopyRefused as refused:
        print(str(refused), file=sys.stderr)
        return 1
    except Exception as exc:  # anything else: name its kind only, its text could hold a value
        print(f"The copy stopped ({type(exc).__name__}). Nothing was saved.", file=sys.stderr)
        return 1
    for note in result.notes:
        print(note)
    for table, rows in result.rows.items():
        print(f"{table}: {rows} rows")
    print(DONE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
