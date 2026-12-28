"""Storage: database size, and deleting old per-request details (Settings -> Storage).

A run keeps two kinds of bulky data: one row per request (request_results) and the server
readings taken during the run (metric_samples). Everything else, the summary, the stages, the
charts, the PDF and the summary/stage/server CSVs, is small and is always kept.
"""

from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from . import config
from .db import IS_SQLITE, MetricSample, RequestResult, Run, Stage, iso


def database_size_bytes(db: Session) -> int | None:
    """Size of the database on disk. None when it cannot be read."""
    if IS_SQLITE:
        path = Path(config.DATABASE_URL.removeprefix("sqlite:///"))
        files = [path, path.with_name(path.name + "-wal")]  # WAL mode keeps recent writes in a side file
        return sum(f.stat().st_size for f in files if f.exists())
    try:
        return int(db.scalar(text("SELECT pg_database_size(current_database())")))
    except Exception:
        # PostgreSQL refuses every further statement in a failed transaction, so undo it:
        # the rest of the Storage page (row counts) must still load.
        db.rollback()
        return None


def detail_counts(db: Session) -> dict:
    return {
        "runs": db.scalar(select(func.count()).select_from(Run)),
        "requests": db.scalar(select(func.count()).select_from(RequestResult)),
        "samples": db.scalar(select(func.count()).select_from(MetricSample)),
    }


def delete_old_details(db: Session, days: int, at: datetime) -> dict:
    """Delete request rows and server readings of runs that finished more than `days` ago.

    Runs still queued or running (no finish time) are never touched. days <= 0 means keep forever.
    The run's summary records when its details were removed, so the run page can say so.
    """
    deleted = {"runs": 0, "requests": 0, "samples": 0}
    if days <= 0:
        return deleted
    cutoff = at - timedelta(days=days)
    # Only runs whose details are still there: the database skips cleaned runs (their summary
    # has details_deleted_at), so an hourly check does not load every old run again.
    not_cleaned = Run.summary["details_deleted_at"].as_string().is_(None)
    run_ids = db.scalars(
        select(Run.id).where(Run.finished_at.is_not(None), Run.finished_at < cutoff, not_cleaned)
    ).all()
    for run_id in run_ids:
        run = db.get(Run, run_id)
        requests = db.execute(delete(RequestResult).where(RequestResult.run_id == run.id)).rowcount or 0
        samples = db.execute(delete(MetricSample).where(MetricSample.run_id == run.id)).rowcount or 0
        # Assign a new dict so SQLAlchemy notices the change in the JSON column.
        run.summary = {**(run.summary or {}), "details_deleted_at": iso(at)}
        # Commit run by run: the database write lock is held only briefly, so a benchmark that is
        # running at the same time is never blocked ("database is locked") by a long clean-up.
        db.commit()
        deleted["runs"] += 1
        deleted["requests"] += requests
        deleted["samples"] += samples
    return deleted


def old_runs(db: Session, days: int, at: datetime) -> list[Run]:
    """Runs that finished more than `days` ago, oldest first (Settings -> Storage, "Delete old runs
    now"). Runs still queued or running have no finish time and are never listed. days <= 0: none."""
    if days <= 0:
        return []
    cutoff = at - timedelta(days=days)
    return list(
        db.scalars(select(Run).where(Run.finished_at.is_not(None), Run.finished_at < cutoff).order_by(Run.finished_at))
    )


def delete_results(db: Session, run_ids: list[int]) -> None:
    """Delete what runs measured (request rows, readings, stages), keeping the runs (Run again). The caller
    commits."""
    for table in (RequestResult, MetricSample, Stage):
        db.execute(delete(table).where(table.run_id.in_(run_ids)))


def delete_runs(db: Session, run_ids: list[int]) -> int:
    """Delete runs completely: request rows, readings, stages and the run itself.
    Explicit deletes so it also works where the database does not cascade. One commit per run
    keeps the write lock short while a benchmark may be running."""
    for run_id in run_ids:
        for table in (RequestResult, MetricSample, Stage):
            db.execute(delete(table).where(table.run_id == run_id))
        db.execute(delete(Run).where(Run.id == run_id))
        db.commit()
    return len(run_ids)
