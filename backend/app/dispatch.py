"""Which run each agent gets next, and the rules around runs that agents execute.

The app no longer runs benchmarks itself: tokenridge-agent asks for work (agent_api.py) and this
module decides what it gets. Runs keep the status they always had (queued, paused, running, ...);
the database is the queue.

- Each agent runs one run at a time, its runs in the order they were made. Different agents run at
  the same time.
- "Pause after" (a line of a run set): when that run ends, the next run of the set gets the status
  "paused"; it holds only its own agent's queue until someone presses Continue, cancels it, or the
  maximum wait of Settings -> Tasks is over (then continue or cancel the rest of the set).
- A failed run stops the rest of its set unless its line has "Continue on failure".
- One endpoint, one run (owner, 2026-12-04; was "one server, one run"): a run waits while another run
  (on any agent) tests the same endpoint, so the same model is never measured twice at once. Different
  endpoints may share an address (an AI gateway sends each model to its own server);
  the endpoint window warns when a second endpoint gets an address already in use.
- A running run whose agent sends nothing for SILENT_SECONDS fails ("The agent stopped answering").
"""

import asyncio
import hmac
import itertools
import logging
import threading
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import agents, settings_store
from .db import Agent, Run, SessionLocal, now, runs_changed

log = logging.getLogger("tokenridge.dispatch")

SILENT_SECONDS = 300
TICK_SECONDS = 2
CHECK_SECONDS = 30  # how long an endpoint check waits for its agent
WAITING = ("queued", "paused")


def server_key(base_url: str) -> str:
    """The server a URL points at: scheme, host and port in lower case, path without "/v1" and "/"."""
    parts = urlsplit((base_url or "").strip())
    path = parts.path.rstrip("/")
    path = path.removesuffix("/v1")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path.rstrip('/')}"


def same_endpoint(run: Run, other: Run) -> bool:
    """Whether two runs test the same endpoint. A run whose endpoint was deleted (no id) is compared by
    its address, so it still never runs next to a run on that server."""
    if run.endpoint_id and other.endpoint_id:
        return run.endpoint_id == other.endpoint_id
    return server_key(run.endpoint_url) == server_key(other.endpoint_url)


class Dispatcher:
    def __init__(self):
        self.live: dict[int, dict] = {}  # progress of running runs, as the agents report it
        self.cancelled: set[int] = set()
        self.last_seen: dict[int, datetime] = {}  # last message from the agent of each running run
        self._lock = threading.Lock()  # one decision at a time: two agents never get the same endpoint
        self.task: asyncio.Task | None = None
        self.checks: dict[int, dict] = {}  # endpoint checks waiting for their agent
        self.check_futures: dict[int, asyncio.Future] = {}
        self._check_ids = itertools.count(1)

    # ---------- start-up and the periodic check ----------

    async def start(self):
        await asyncio.to_thread(self._resume_once)
        self.task = asyncio.create_task(self._loop())

    def _resume_once(self) -> None:
        with SessionLocal() as db:
            self.resume_after_restart(db)

    def resume_after_restart(self, db: Session) -> None:
        """A run on an agent goes on: the agent keeps its job token (stored on the run) and reports
        again. Its silent timer starts now, so a run whose agent never comes back still fails.
        Runs from before agents existed ran inside the app and cannot be resumed."""
        for run_id in db.scalars(select(Run.id).where(Run.status == "running", Run.agent_id.is_not(None))):
            self.touch(run_id)
        db.execute(
            update(Run)
            .where(Run.status == "running", Run.agent_id.is_(None))
            .values(status="failed", error="Interrupted: the app was restarted", finished_at=now())
        )
        db.commit()

    async def _loop(self):
        while True:
            try:
                await asyncio.to_thread(self._tick_once)
            except Exception:
                log.exception("dispatcher check failed")
            await asyncio.sleep(TICK_SECONDS)

    def _tick_once(self):
        with SessionLocal() as db:
            self.tick(db)

    def tick(self, db: Session) -> None:
        """Ends pauses whose wait is over, fails silent runs and runs whose agent is gone."""
        self._end_pauses(db)
        self._fail_silent_runs(db)
        self._fail_runs_without_agent(db)
        db.commit()
        self._forget_ended_runs(db)

    # ---------- the next run of an agent ----------

    def next_run_for(self, db: Session, agent: Agent) -> Run | None:
        """The run this agent should start now (marked running), or None."""
        with self._lock:
            db.expire_all()  # see what other requests committed meanwhile
            if not agent.enabled or agents.running_run_id(db, agent):
                return None
            run = self._first_waiting(db, agent.id)
            if run is None or run.status != "queued" or self._server_busy(db, run):
                return None
            run.status, run.started_at = "running", now()
            db.commit()
            self.touch(run.id)
            self.live[run.id] = {"progress": 0.0, "text": "Starting", "stage": 0, "stages": 0}
            return run

    @staticmethod
    def _first_waiting(db: Session, agent_id: int) -> Run | None:
        return db.scalar(select(Run).where(Run.agent_id == agent_id, Run.status.in_(WAITING)).order_by(Run.id))

    @staticmethod
    def _server_busy(db: Session, run: Run) -> Run | None:
        """The running run that tests the same endpoint as `run`, if any."""
        for other in db.scalars(select(Run).where(Run.status == "running", Run.id != run.id)):
            if same_endpoint(run, other):
                return other
        return None

    def wait_reason(self, db: Session, run: Run) -> str:
        """Why a queued run has not started yet ("" when nothing holds it)."""
        if run.status != "queued":
            return ""
        agent = db.get(Agent, run.agent_id) if run.agent_id else None
        if agent is None:
            return "Waiting: no agent" if not run.agent_name else "The agent was removed"
        if not agent.enabled:
            return "Waiting: the agent is turned off"
        busy = agents.running_run_id(db, agent)
        if busy:
            return f"Waiting: the agent is busy with run #{busy}"
        first = self._first_waiting(db, agent.id)
        if first is not None and first.id != run.id:
            return f"Waiting for run #{first.id} on the same agent"
        same = self._server_busy(db, run)
        if same is not None:
            return f"Waiting for run #{same.id} on the same endpoint"
        if agents.agent_status(db, agent) == "offline":
            return "Waiting: the agent is offline"
        return ""

    def wait_reasons(self, db: Session, runs: list[Run]) -> dict[int, str]:
        """wait_reason of many runs at once (the Runs list): the same answers from four reads, instead of
        several reads per waiting run (one of them loaded every running run whole)."""
        queued = [run for run in runs if run.status == "queued"]
        agent_ids = {run.agent_id for run in queued if run.agent_id}
        if not queued:
            return {}
        by_id = {agent.id: agent for agent in db.scalars(select(Agent).where(Agent.id.in_(agent_ids)))}
        running = db.execute(
            select(Run.id, Run.agent_id, Run.endpoint_id, Run.endpoint_url).where(Run.status == "running")
        ).all()
        busy: dict[int, int] = {}
        for row in running:
            busy.setdefault(row.agent_id, row.id)
        first_query = select(Run.agent_id, func.min(Run.id)).where(Run.agent_id.in_(agent_ids), Run.status.in_(WAITING))
        first = dict(db.execute(first_query.group_by(Run.agent_id)).all())
        reasons = {}
        for run in queued:
            agent = by_id.get(run.agent_id) if run.agent_id else None
            same = next((other for other in running if other.id != run.id and same_endpoint(run, other)), None)
            if agent is None:
                reason = "Waiting: no agent" if not run.agent_name else "The agent was removed"
            elif not agent.enabled:
                reason = "Waiting: the agent is turned off"
            elif busy.get(agent.id):
                reason = f"Waiting: the agent is busy with run #{busy[agent.id]}"
            elif first.get(agent.id) is not None and first[agent.id] != run.id:
                reason = f"Waiting for run #{first[agent.id]} on the same agent"
            elif same is not None:
                reason = f"Waiting for run #{same.id} on the same endpoint"
            elif not agents.needs_token(agent) and not agents.contacted_lately(agent):
                reason = "Waiting: the agent is offline"
            else:
                reason = ""
            reasons[run.id] = reason
        return reasons

    # ---------- messages from agents ----------

    def touch(self, run_id: int) -> None:
        self.last_seen[run_id] = now()

    def cancel(self, run_id: int) -> None:
        self.cancelled.add(run_id)

    def cancel_test(self, db: Session, run: Run, by: str) -> None:
        """Cancel every run of this run's test (its set, or just itself) that has not finished. Waiting runs
        are cancelled at once; a running one stops when its agent hears of it. Under the lock agents get
        their runs with, so none of them starts in between."""
        with self._lock:
            db.expire_all()  # see what other requests committed meanwhile
            same_test = Run.group_id == run.group_id if run.group_id else Run.id == run.id
            for member in db.scalars(select(Run).where(same_test).order_by(Run.id)):
                if member.status in (*WAITING, "saved"):
                    end_pause(member, "cancelled", by)
                    member.status, member.finished_at = "cancelled", now()
                elif member.status == "running":
                    self.cancel(member.id)
            db.commit()

    def is_cancelled(self, run_id: int) -> bool:
        return run_id in self.cancelled

    def forget(self, run_id: int) -> None:
        if self.live.pop(run_id, None) is not None:
            runs_changed[0] += 1  # a Runs list made while a finished run still showed progress is made again
        self.last_seen.pop(run_id, None)
        self.cancelled.discard(run_id)

    # ---------- job tokens: what an agent uses for the calls of one run ----------

    @staticmethod
    def new_job_token(run: Run) -> str:
        """A new token for the calls of this run; only its hash is kept, on the run (the caller commits).
        The run keeps it after it ends, so late calls get "no longer running" instead of "unknown"."""
        token = agents.new_secret()
        run.job_token_hash = agents.hash_secret(token)
        return token

    @staticmethod
    def job_token_state(run: Run | None, token: str) -> str:
        """ "ok" (the job of this running run), "ended" (its job is over), or "unknown"."""
        if run is None or not token or not run.job_token_hash:
            return "unknown"
        if not hmac.compare_digest(run.job_token_hash, agents.hash_secret(token)):
            return "unknown"
        return "ok" if run.status == "running" else "ended"

    # ---------- endpoint checks, handed to an agent and awaited ----------

    async def ask_check(self, agent_id: int, job: dict, timeout: float = CHECK_SECONDS) -> dict:
        """Give a check to an agent and wait for its answer. Raises TimeoutError."""
        check_id = next(self._check_ids)
        future = asyncio.get_running_loop().create_future()
        self.checks[check_id] = {"agent_id": agent_id, "job": {**job, "kind": "check", "check_id": check_id}}
        self.check_futures[check_id] = future
        try:
            return await asyncio.wait_for(future, timeout)
        finally:
            self.checks.pop(check_id, None)
            self.check_futures.pop(check_id, None)

    def take_check(self, agent_id: int) -> dict | None:
        """The oldest check waiting for this agent, removed from the waiting list."""
        for _check_id, check in list(self.checks.items()):
            if check["agent_id"] == agent_id and not check.get("taken"):
                check["taken"] = True
                return check["job"]
        return None

    def check_answered(self, check_id: int, agent_id: int, result: dict) -> bool:
        check, future = self.checks.get(check_id), self.check_futures.get(check_id)
        if not check or check["agent_id"] != agent_id or future is None or future.done():
            return False
        future.set_result(result)
        return True

    def run_finished(self, db: Session, run_id: int) -> None:
        """After a run ended: a failure stops the rest of its set, else "Pause after" pauses the next."""
        self.forget(run_id)
        if not stop_set_after_failure(db, run_id):
            pause_next(db, run_id)
        db.commit()

    def agent_restarted(self, db: Session, agent: Agent, why: str = "The agent restarted during this run") -> int:
        """An agent signed up again (or signed off): the run it was running is gone with its old process."""
        count = 0
        for run in db.scalars(select(Run).where(Run.agent_id == agent.id, Run.status == "running")):
            run.status, run.error, run.finished_at = "failed", why, now()
            count += 1
            self.run_finished(db, run.id)
        db.commit()
        return count

    def _end_pauses(self, db: Session) -> None:
        settings = settings_store.get_setting(db, "pauses")
        for run in list(db.scalars(select(Run).where(Run.status == "paused"))):
            minutes = wait_minutes(run, settings)
            if minutes is None or now() < (run.paused_at or now()) + timedelta(minutes=minutes):
                continue
            if settings["when_over"] == "continue":
                end_pause(run, "timer_continued")
                run.status = "queued"
                continue
            # Cancel this run and the rest of its set that has not started.
            note = f"Cancelled: nobody pressed Continue within {minutes} minute{'' if minutes == 1 else 's'} (Settings -> Tasks)."
            rest = select(Run).where(Run.id >= run.id, Run.status.in_(WAITING))
            rest = rest.where(Run.group_id == run.group_id) if run.group_id else rest.where(Run.id == run.id)
            for later in db.scalars(rest):
                end_pause(later, "timer_cancelled")
                later.status, later.error, later.finished_at = "cancelled", note, now()

    def _fail_silent_runs(self, db: Session) -> None:
        limit = now() - timedelta(seconds=SILENT_SECONDS)
        for run in list(db.scalars(select(Run).where(Run.status == "running", Run.agent_id.is_not(None)))):
            seen = self.last_seen.get(run.id) or run.started_at or now()
            if seen < limit:
                run.status, run.finished_at = "failed", now()
                run.error = f"The agent stopped answering (nothing for {SILENT_SECONDS // 60} minutes)"
                self.run_finished(db, run.id)

    def _forget_ended_runs(self, db: Session) -> None:
        """What an agent's call left for a run that ended meanwhile (its progress arrived after its finish)."""
        kept = set(self.live) | set(self.last_seen) | self.cancelled
        if not kept:
            return
        running = set(db.scalars(select(Run.id).where(Run.id.in_(kept), Run.status == "running")))
        for run_id in kept - running:
            self.forget(run_id)

    def _fail_runs_without_agent(self, db: Session) -> None:
        """Waiting runs without an agent (removed, or from before agents existed) fail."""
        for run in list(db.scalars(select(Run).where(Run.agent_id.is_(None), Run.status.in_(WAITING)))):
            end_pause(run, "stopped")
            run.error = "The agent was removed" if run.agent_name else "No agent: pick one with Run again"
            run.status, run.finished_at = "failed", now()


# ---------- run sets: "Continue on failure" and "Pause after" ----------


def stop_set_after_failure(db: Session, run_id: int) -> bool:
    """When a run of a set failed (for example its endpoint could not be reached) and its task does
    not have "Continue on failure", the runs after it are not run: they are marked failed with the
    reason. Returns True when it stopped the set."""
    run = db.get(Run, run_id)
    if not run or run.status != "failed" or not run.group_id or run.continue_on_failure:
        return False
    name = run.variant or run.endpoint_name
    note = f'Not run: "{name}" failed before it, and "Continue on failure" is off for that task.'
    rest = list(
        db.scalars(
            select(Run).where(
                Run.group_id == run.group_id, Run.id > run.id, Run.status.in_(["queued", "paused", "saved"])
            )
        )
    )
    for later in rest:
        end_pause(later, "stopped")
        later.status, later.error, later.finished_at = "failed", note, now()
    db.flush()
    return bool(rest)


def pause_next(db: Session, run_id: int) -> None:
    """After a run with "Pause after": the next waiting run of its set is paused."""
    run = db.get(Run, run_id)
    if not run or not run.pause_after or not run.group_id:
        return
    following = db.scalar(
        select(Run).where(Run.group_id == run.group_id, Run.id > run.id, Run.status == "queued").order_by(Run.id)
    )
    if following:
        following.status, following.paused_at = "paused", now()
        following.pause_minutes = run.pause_minutes  # this pause's own wait, if one was set
        db.flush()


def end_pause(run: Run, how: str, by: str = "") -> None:
    """Note how the wait of a paused run ended (shown on the Pause tab); call it before its status changes."""
    if run.status == "paused":
        run.pause_end, run.pause_ended_at, run.pause_ended_by = how, now(), by


def wait_minutes(run: Run, settings: dict) -> int | None:
    """How long this pause waits: its own time, never more than the longest custom task time in
    Settings. None = no limit (neither is set)."""
    longest = settings["max_wait_minutes"]
    if not longest:
        return run.pause_minutes or None
    return min(run.pause_minutes or longest, longest)


def pause_when_over(run: Run) -> str | None:
    """What happens when a paused run's wait is over: "continue" or "cancel" (Settings -> Tasks)."""
    if run.status != "paused":
        return None
    with SessionLocal() as db:
        return settings_store.get_setting(db, "pauses")["when_over"]


def paused_until(run: Run) -> datetime | None:
    """When the wait of a paused run is over (for the Runs page), or None."""
    if run.status != "paused" or not run.paused_at:
        return None
    with SessionLocal() as db:
        minutes = wait_minutes(run, settings_store.get_setting(db, "pauses"))
    return None if minutes is None else run.paused_at + timedelta(minutes=minutes)


dispatcher = Dispatcher()
