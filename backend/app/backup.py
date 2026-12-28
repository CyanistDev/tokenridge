"""Copies of the data.

Run by hand:   docker exec tokenridge python -m app.backup
  SQLite:      writes a copy to <data>/backups/ (safe while the app runs) and says how to put it back
               (python -m app.backup restore <name>, with the app stopped).
  PostgreSQL:  prints the pg_dump command to run instead (the app image has no PostgreSQL tools).

At start-up, before a database update, db.upgrade_schema() makes a copy of SQLite with
copy_before_update(); a failed update puts that copy back with restore().
"""

import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR, DATABASE_URL

log = logging.getLogger("tokenridge.backup")
BACKUP_DIR = DATA_DIR / "backups"
AUTOMATIC_PREFIX = "before-update-"
AUTOMATIC_KEPT = 5  # automatic copies kept; copies made by hand are never removed
SQLITE_PREFIX = "sqlite:///"


def is_sqlite(url: str = DATABASE_URL) -> bool:
    return url.startswith(SQLITE_PREFIX)


def sqlite_file(url: str = DATABASE_URL) -> Path:
    return Path(url[len(SQLITE_PREFIX) :])


def copy_sqlite(source: Path, target: Path) -> Path:
    """A consistent copy, also while the app writes (SQLite's own backup function)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as reader, sqlite3.connect(target) as writer:
        reader.backup(writer)
        # One plain file: the copy would keep the app's WAL mode, so anything opening it left -wal and -shm files.
        writer.execute("PRAGMA journal_mode=DELETE")
    reader.close()
    writer.close()
    return target


def stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d-%H%M%S")


def copy_before_update(source: Path, from_version: str, to_version: str, folder: Path = BACKUP_DIR) -> Path:
    """The copy made before a database update; only the newest AUTOMATIC_KEPT of these are kept."""
    target = folder / f"{AUTOMATIC_PREFIX}{from_version}-to-{to_version}-{stamp()}.db"
    copy_sqlite(source, target)
    remove_old_automatic_copies(folder)
    return target


def remove_old_automatic_copies(folder: Path = BACKUP_DIR) -> None:
    copies = sorted(folder.glob(AUTOMATIC_PREFIX + "*.db"), key=lambda p: p.stat().st_mtime)
    for old in copies[:-AUTOMATIC_KEPT]:
        for path in (old, old.with_name(old.name + "-wal"), old.with_name(old.name + "-shm")):
            path.unlink(missing_ok=True)


def restore(copy: Path, target: Path) -> None:
    """Put a copy back over the database file (the app must not have it open)."""
    for suffix in ("-wal", "-shm"):
        target.with_name(target.name + suffix).unlink(missing_ok=True)
    copy_sqlite(copy, target)


def restore_steps(copy_name: str) -> str:
    return (
        "To put this copy back: docker compose stop tokenridge tokenridge-agent, then "
        f"docker compose run --rm --no-deps --entrypoint python tokenridge -m app.backup restore {copy_name}, "
        "then docker compose up -d."
    )


PG_DUMP_HELP = """This app uses PostgreSQL. Make the copy with PostgreSQL's own tool, pg_dump, on a machine or in a
container that has it (the same major version as the server), with the address from DATABASE_URL:

  pg_dump --format=custom --file=tokenridge.dump "postgresql://USER:PASSWORD@HOST:5432/DATABASE"

Put it back with:  pg_restore --clean --dbname="postgresql://USER:PASSWORD@HOST:5432/DATABASE" tokenridge.dump"""


def main(args: list[str]) -> int:
    # 1. PostgreSQL: the database's own tool makes and restores copies.
    if not is_sqlite():
        print(PG_DUMP_HELP)
        return 0
    # 2. "restore <name>": put a copy from the backups folder back (the app must be stopped).
    if args[:1] == ["restore"]:
        if len(args) != 2 or not (BACKUP_DIR / Path(args[1]).name).is_file():
            print(f"Usage: python -m app.backup restore <name of a file in {BACKUP_DIR}>")
            return 2
        restore(BACKUP_DIR / Path(args[1]).name, sqlite_file())
        print(f"Put back: {args[1]}. Start the app again.")
        return 0
    # 3. No arguments: a consistent copy next to the data, named by the time.
    target = copy_sqlite(sqlite_file(), BACKUP_DIR / f"tokenridge-{stamp()}.db")
    print(f"Copy written: {target}")
    print(restore_steps(target.name))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
