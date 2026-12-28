"""Database engine, session factory and table definitions."""

import asyncio
import logging
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends
from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    TypeDecorator,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from . import secret_box
from .config import DATABASE_URL

IS_SQLITE = DATABASE_URL.startswith("sqlite")
log = logging.getLogger("tokenridge.db")


engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if IS_SQLITE else {},
    pool_pre_ping=True,
)


def on_event_loop() -> bool:
    """True in the thread that runs the event loop (an async route or task), False in a worker thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@event.listens_for(engine, "checkout")
def _warn_on_event_loop(*_):
    # Waiting for a connection on the event loop freezes the whole app when the pool is full: the
    # connections are given back on that same loop (soak test, 2026-12-26). Async code uses the
    # database through asyncio.to_thread; this names any place that does not.
    if on_event_loop():
        log.warning("database used on the event loop", stack_info=True)


if IS_SQLITE:

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        # Space of deleted rows can be given back to the disk (the hourly clean-up does it). Takes effect only
        # on a new, empty file, so before journal_mode (which writes the file's header); an existing file is
        # switched once at start-up (reclaim_space_setup).
        cur.execute("PRAGMA auto_vacuum=INCREMENTAL")
        cur.execute("PRAGMA journal_mode=WAL")  # readers do not block the writer
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


SessionLocal = sessionmaker(engine, expire_on_commit=False)


async def get_db():
    # async: closing the session (its connection back to the pool) never waits for a worker thread.
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# A route's database session: `db: SessionDep`.
SessionDep = Annotated[Session, Depends(get_db)]


def new_session_key() -> str:
    return secrets.token_urlsafe(32)


def now() -> datetime:
    """Current UTC time, stored without tzinfo so SQLite and PostgreSQL agree."""
    return datetime.now(UTC).replace(tzinfo=None)


def as_utc(dt: datetime) -> datetime:
    """A time as the database keeps it: UTC without tzinfo (times without tzinfo are taken as UTC)."""
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") + "Z" if dt else None


class Base(DeclarativeBase):
    pass


class EncryptedText(TypeDecorator):
    """A text column stored encrypted (secret_box). Code reads and writes plain text."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return secret_box.encrypt(value)

    def process_result_value(self, value, dialect):
        # Silent here: the row (and so the endpoint's name) is not known. The start-up check
        # (main.report_unreadable_secrets) names each endpoint whose key cannot be read.
        return secret_box.decrypt(value, None)


# Which user is in which group.
user_groups = Table(
    "user_groups",
    Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("group_id", ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True),
)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    # Role given to this user directly: none | reader | tester | admin.
    # The user also gets the role of every group they are in; the highest one counts.
    role: Mapped[str] = mapped_column(String(16))
    password_hash: Mapped[str] = mapped_column(String(256), default="")  # empty for SSO users
    source: Mapped[str] = mapped_column(String(8), default="local")  # local | sso
    sso_subject: Mapped[str] = mapped_column(String(300), default="")  # "<issuer>|<sub>" for SSO users
    display_name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    sso_groups: Mapped[list] = mapped_column(JSON, default=list)  # groups the SSO provider sent last time
    # In the sign-in cookie; a new key signs out every session (password change, Sign out everywhere).
    session_key: Mapped[str] = mapped_column(String(64), default=new_session_key)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=now, nullable=True)

    groups: Mapped[list["Group"]] = relationship(secondary=user_groups, back_populates="members")


class Group(Base):
    """A group of users with one permission level. Can mirror a group of the SSO provider."""

    __tablename__ = "groups"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    role: Mapped[str] = mapped_column(String(16), default="reader")  # reader | tester | admin
    sso_group: Mapped[str] = mapped_column(String(300), default="")  # name of the SSO group to sync from
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    members: Mapped[list[User]] = relationship(secondary=user_groups, back_populates="groups")


class AppSetting(Base):
    """Settings changed in the UI (for example SSO), stored as JSON values."""

    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class Endpoint(Base):
    __tablename__ = "endpoints"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    base_url: Mapped[str] = mapped_column(String(500))  # e.g. http://host:8000/v1
    api_key: Mapped[str] = mapped_column(EncryptedText, default="")  # stored encrypted
    model: Mapped[str] = mapped_column(String(200), default="")
    metrics_url: Mapped[str] = mapped_column(String(500), default="")  # blank = derived
    tls_verify: Mapped[bool] = mapped_column(Boolean, default=True)  # False = skip certificate checks
    notes: Mapped[str] = mapped_column(Text, default="")
    # AI assistant: the endpoint chosen when a chat starts (one at a time), and one used only by
    # the assistant (not offered for test runs).
    ai_default: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_only: Mapped[bool] = mapped_column(Boolean, default=False)
    # How long the agent keeps trying the endpoint at the start of a run before the run fails.
    give_up_minutes: Mapped[int] = mapped_column(Integer, default=1)  # unused since 2026-11-29: on the run now
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Agent(Base):
    """A tokenridge-agent that runs benchmarks and endpoint checks for the app (Settings -> Agents).
    Secrets are stored only as SHA-256 hashes: the sign-up token (kept in the agent's environment)
    and the agent key it gets in exchange each time it starts."""

    __tablename__ = "agents"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)  # unused since 2026-11-29 (kept for old databases)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)  # False = turned off: no new jobs
    key_hash: Mapped[str] = mapped_column(String(64), default="")
    # The current key came from the shared AGENT_SIGNUP_TOKEN: refused while SECURE_AGENTS is on.
    shared_key: Mapped[bool] = mapped_column(Boolean, default=False)
    signup_hash: Mapped[str] = mapped_column(String(64), default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_address: Mapped[str] = mapped_column(String(64), default="")
    versions: Mapped[dict] = mapped_column(JSON, default=dict)  # {"guidellm", "aiperf", "agent"} as reported


class AuditEvent(Base):
    """One line of the audit log (audit.py): who did what, to which item, from where. Never a secret."""

    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    username: Mapped[str] = mapped_column(String(200), default="")
    action: Mapped[str] = mapped_column(String(200))  # plain words, e.g. "Edited endpoint"
    target_kind: Mapped[str] = mapped_column(String(50), default="")
    target_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_name: Mapped[str] = mapped_column(String(300), default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)  # e.g. {"role": ["reader", "tester"]}
    address: Mapped[str] = mapped_column(String(100), default="")


class CaCert(Base):
    """CA certificate trusted by the app for all endpoints (Settings page)."""

    __tablename__ = "ca_certs"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    pem: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Kubeconfig(Base):
    """A kubeconfig for kubectl and helm tasks (Settings -> Kubeconfigs). The content is stored
    encrypted and never sent back to the browser; `summary` holds its contexts and cluster addresses."""

    __tablename__ = "kubeconfigs"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)
    content: Mapped[str] = mapped_column(EncryptedText, default="")
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PromptSet(Base):
    """A named list of prompts that suites can use (Test suites -> Prompt sets tab).

    Built-in sets ship with the app (source = the benchmark, e.g. "MT-Bench") and are locked:
    they cannot be edited or deleted, only cloned into an editable copy. source "" = made by a user."""

    __tablename__ = "prompt_sets"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    prompt_ids: Mapped[list] = mapped_column(JSON, default=list)  # prompt_texts ids, in sending order (prompt_store.py)
    # Pictures per prompt: a list of picture ids (prompt_images table) for each prompt, [] = none.
    prompt_images: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(80), default="")
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class PromptImage(Base):
    """A picture on prompts (see pictures.py): stored once per content, shared by every set, suite
    and run that uses it, and deleted by the hourly clean-up once nothing uses it."""

    __tablename__ = "prompt_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    media_type: Mapped[str] = mapped_column(String(20))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PromptText(Base):
    """A prompt text or system prompt text, stored once per content, compressed with zlib (see
    prompt_store.py); deleted by the hourly clean-up once nothing points to it."""

    __tablename__ = "prompt_texts"
    id: Mapped[int] = mapped_column(primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size: Mapped[int] = mapped_column(Integer)  # characters
    data: Mapped[bytes] = mapped_column(LargeBinary)


class Revision(Base):
    """One saved state of a test suite, prompt set or system prompt (revisions.py): every save that changes
    something adds one. A run points to the revisions it used (config["revision_ids"]) and reads its prompts
    from them. Kind "prompts": the prompts of a run from before revisions (no item)."""

    __tablename__ = "revisions"
    __table_args__ = (UniqueConstraint("kind", "item_id", "number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # suite, prompt_set, system_prompt, prompts
    item_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    number: Mapped[int] = mapped_column(Integer)  # 1, 2, ... per item
    name: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    prompt_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)  # prompt_texts ids, in sending order
    text_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # its system prompt text (prompt_texts id)
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # the rest: description, suite settings, pictures


class SystemPrompt(Base):
    """A named system prompt that suites can choose (Test suites -> System prompts tab). It is sent as
    the system message before every prompt, without the random tag, so the server can cache it.
    Built-in ones (source = where the text comes from) are locked like built-in prompt sets."""

    __tablename__ = "system_prompts"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    text_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # prompt_texts id (prompt_store.py)
    source: Mapped[str] = mapped_column(String(80), default="")
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class Suite(Base):
    __tablename__ = "suites"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    config: Mapped[dict] = mapped_column(JSON)
    # Built-in suites ship with the app and are locked: view, use in runs and clone, not edit or delete.
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(64), default="")  # empty for suites made by older versions
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class Run(Base):
    __tablename__ = "runs"
    # A deleted run's number is never given to a new run (links, chats and PDFs name runs by number).
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    # Names and config are copied in, so a run stays readable after its
    # suite or endpoint is edited or deleted.
    suite_id: Mapped[int | None] = mapped_column(ForeignKey("suites.id", ondelete="SET NULL"))
    suite_name: Mapped[str] = mapped_column(String(120))
    endpoint_id: Mapped[int | None] = mapped_column(ForeignKey("endpoints.id", ondelete="SET NULL"))
    endpoint_name: Mapped[str] = mapped_column(String(120))
    endpoint_url: Mapped[str] = mapped_column(String(500))
    model: Mapped[str] = mapped_column(String(200))
    config: Mapped[dict] = mapped_column(JSON)
    summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    # Runs started together from one endpoint list form a set; group_id is the id of the set's
    # first run. variant = the label of this entry (its name, or one made from its request fields).
    variant: Mapped[str] = mapped_column(String(80), default="")
    group_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # "Pause after": when this run of a set ends, the next run of the set waits (status "paused")
    # until someone presses Continue or the maximum wait (Settings -> Tasks) is over.
    pause_after: Mapped[bool] = mapped_column(Boolean, default=False)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # when this run started to wait
    # How that wait ended (dispatch.end_pause): continued, cancelled (by pause_ended_by), timer_continued,
    # timer_cancelled, stopped (with its set or agent); "" = still waiting, never waited, or before 2026-11-29.
    pause_end: Mapped[str] = mapped_column(String(20), default="")
    pause_ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pause_ended_by: Mapped[str] = mapped_column(String(64), default="")
    # Wait of this pause in minutes (the Pause task's own time); None = the longest wait from Settings.
    # On the run with pause_after it is the chosen time; it is copied to the run that waits.
    pause_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The pause's own name (Pause task, ⚙), shown on the run page; on the run with pause_after, like pause_minutes.
    pause_name: Mapped[str] = mapped_column(String(30), default="")
    # The request fields (kwargs) of this run's line in the New run window, kept apart for Clone
    # (config.extra_body has them merged with the suite's). None = a run from before this was kept.
    entry_fields: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # "Continue on failure" (task setting): off = when this run fails, the rest of its set is not run.
    continue_on_failure: Mapped[bool] = mapped_column(Boolean, default=False)
    # "Give up after" (task setting): minutes the run keeps trying its endpoint at its start.
    # None = the default from Settings -> Tasks when the run starts.
    give_up_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The agent that runs it (chosen in New run); the name is copied so old runs stay readable.
    # NULL on runs made before agents existed (they ran inside the app).
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    agent_name: Mapped[str] = mapped_column(String(50), default="")
    # kubectl / helm / curl tasks the agent runs right before and right after this run (New run,
    # "Other tasks"), as typed: {tool, line, kubeconfig_id, values, minutes, ...}; and their results.
    tasks_before: Mapped[list | None] = mapped_column(JSON, nullable=True)
    tasks_after: Mapped[list | None] = mapped_column(JSON, nullable=True)
    task_results: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Hash of the job token the agent uses for this run's calls; kept here so a restart of the app
    # does not end a running test. "" when no agent has the run.
    job_token_hash: Mapped[str] = mapped_column(String(128), default="")

    stages: Mapped[list["Stage"]] = relationship(
        cascade="all, delete-orphan", order_by="Stage.id", passive_deletes=True
    )


class Schedule(Base):
    """A test planned for later: which suite on which endpoints, and when."""

    __tablename__ = "schedules"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(180))  # becomes the run name
    suite_id: Mapped[int | None] = mapped_column(ForeignKey("suites.id", ondelete="SET NULL"))
    endpoint_ids: Mapped[list] = mapped_column(JSON)
    model: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    run_at: Mapped[datetime] = mapped_column(DateTime, index=True)  # next start time (UTC)
    # How it repeats: once | hourly | daily | weekly | custom. Every repeating test runs by `cron`
    # (5 fields, UTC); hourly/daily/weekly are cron expressions made from the start time.
    repeat: Mapped[str] = mapped_column(String(16), default="once")
    cron: Mapped[str] = mapped_column(String(120), default="")  # "" for once
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)  # False = paused or finished
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_run_ids: Mapped[list] = mapped_column(JSON, default=list)
    last_error: Mapped[str] = mapped_column(Text, default="")
    # The endpoint list: [{"endpoint_id", "name", "fields"}]. Empty (older tests) = endpoint_ids, no fields.
    entries: Mapped[list] = mapped_column(JSON, default=list)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)


class Stage(Base):
    """One load step: a single repetition at a single concurrency level."""

    __tablename__ = "stages"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    repetition: Mapped[int] = mapped_column(Integer)
    concurrency: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    metrics: Mapped[dict] = mapped_column(JSON)  # measured by this app (client side)
    vllm: Mapped[dict] = mapped_column(JSON)  # from the server's /metrics endpoint


class RequestResult(Base):
    __tablename__ = "request_results"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    stage_id: Mapped[int] = mapped_column(ForeignKey("stages.id", ondelete="CASCADE"), index=True)
    offset_s: Mapped[float] = mapped_column(Float)  # start time inside the stage
    ok: Mapped[bool] = mapped_column(Boolean)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(String(500), default="")
    ttft_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    itl_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    tokens_per_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)


class MetricSample(Base):
    """Server gauges sampled while a stage runs (for the timeline chart)."""

    __tablename__ = "metric_samples"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    stage_id: Mapped[int] = mapped_column(ForeignKey("stages.id", ondelete="CASCADE"), index=True)
    t: Mapped[float] = mapped_column(Float)  # seconds since run start
    data: Mapped[dict] = mapped_column(JSON)


# How often finished runs were added, changed or deleted in this app process (the Runs list keeps its finished
# runs' part until this changes). Counted after the commit, so a list made in between never keeps old values.
FINISHED = ("completed", "failed", "cancelled")
runs_changed = [0]


def _touches_runs(statement) -> bool:
    return getattr(getattr(statement, "table", None), "name", "") == "runs"


@event.listens_for(Session, "after_flush")
def _note_run_changes(session, _flush_context) -> None:
    # A run that starts or reports does not change the finished part; one that ends, or a finished one, does.
    # The status is read from what is loaded (no database read during a save); not loaded counts as a change.
    changed = (*session.new, *session.dirty)
    # Deleting an endpoint, agent or suite clears its id on old runs in the database (ON DELETE SET NULL).
    if any(isinstance(item, (Run, Endpoint, Agent, Suite)) for item in session.deleted) or any(
        isinstance(item, Run) and sa_inspect(item).dict.get("status", FINISHED[0]) in FINISHED for item in changed
    ):
        session.info["runs_changed"] = True


@event.listens_for(Session, "do_orm_execute")
def _note_run_statements(state) -> None:
    if (state.is_update or state.is_delete or state.is_insert) and _touches_runs(state.statement):
        state.session.info["runs_changed"] = True


@event.listens_for(Session, "after_commit")
def _count_run_changes(session) -> None:
    if session.info.pop("runs_changed", False):
        runs_changed[0] += 1


@event.listens_for(Session, "after_rollback")
def _forget_run_changes(session) -> None:
    session.info.pop("runs_changed", None)


class AiChat(Base):
    """One conversation with the AI assistant. Each user sees only their own."""

    __tablename__ = "ai_chats"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(120), default="New chat")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    messages: Mapped[list["AiMessage"]] = relationship(
        back_populates="chat", cascade="all, delete-orphan", order_by="AiMessage.id"
    )


class AiMessage(Base):
    """One message of a chat, in the OpenAI chat format: role user | assistant | tool.
    `data` holds what the format needs besides the text (tool_calls, tool_call_id, the
    thinking, a proposal and its state, the page the user was on)."""

    __tablename__ = "ai_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("ai_chats.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    chat: Mapped[AiChat] = relationship(back_populates="messages")


# Longest run, suite and endpoint name. Names show in lists, chart legends and hover panels,
# which are laid out for this length.
NAME_MAX = 50
LABEL_MAX = 30  # the optional label of one endpoint line in the New run window


MIGRATIONS = Path(__file__).parent / "migrations"


def migration_versions(connection) -> tuple[str | None, str]:
    """(the database's version, the newest version this app has). One update per public release:
    0002 = public 0.1.0, 0.1.13 = public 0.2.0, later ones named after their public release."""
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    head = ScriptDirectory(str(MIGRATIONS)).get_current_head()
    return MigrationContext.configure(connection).get_current_revision(), head


def known_versions() -> list[str]:
    """Every database version this app knows, oldest first."""
    from alembic.script import ScriptDirectory

    return [script.revision for script in reversed(list(ScriptDirectory(str(MIGRATIONS)).walk_revisions()))]


def too_new_message(version: str, head: str) -> str:
    from . import backup
    from .config import APP_VERSION

    made_by = f"TokenRidge {version} or later" if version[:1].isdigit() and "." in version else "a newer TokenRidge"
    return (
        f"This data has database version {version}, from {made_by}. This app is {APP_VERSION} and knows database "
        f"versions up to {head}. Nothing was changed. Start that version or newer, or put back a copy from before "
        f"that update ({backup.BACKUP_DIR}/{backup.AUTOMATIC_PREFIX}...): {backup.restore_steps('<name>')}"
    )


def database_version(db) -> str | None:
    """The version stored in the database (alembic_version), for Settings -> Storage."""
    from sqlalchemy import text

    try:
        return db.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except Exception:
        return None


def upgrade_schema() -> None:
    """Bring the database up to date at start-up.

    1. A database with tables and a pending update (SQLite): a copy is made first (backup.py). If the
       copy cannot be made, the update does not start and the app stops.
    2. create_all() creates tables that do not exist yet. A new database is then complete and is only
       marked as the newest version (no migration runs).
    3. Otherwise Alembic runs the migrations in `app/migrations/versions/` that this database has not had
       yet (it remembers them in the table `alembic_version`). A change to an existing table is
       a new migration file there (the command that makes one is in `app/migrations/alembic.ini`).
    4. A failed update: PostgreSQL rolls it back; SQLite gets its copy back (its table changes are
       not always inside the transaction). The app then stops, so it never runs on a half-updated
       database, and the log says what happened.
    """
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    from . import backup
    from .config import APP_VERSION

    with engine.connect() as connection:
        has_tables = bool(inspect(connection).get_table_names())
        version, head = migration_versions(connection)
    if version is not None and version not in known_versions():
        message = too_new_message(version, head)  # an older app on newer data: change nothing
        logging.getLogger("tokenridge.db").error(message)
        raise RuntimeError(message)
    copy = None
    if has_tables and version != head and backup.is_sqlite(str(engine.url)):
        try:
            copy = backup.copy_before_update(backup.sqlite_file(str(engine.url)), version or "none", head)
        except Exception as exc:
            logging.getLogger("tokenridge.db").error("No copy could be made before the database update: %s", exc)
            raise RuntimeError(
                f"Database update stopped before it started: no copy could be made in {backup.BACKUP_DIR} ({exc}). "
                "Nothing was changed. Free some disk space and start the app again."
            ) from exc
        logging.getLogger("tokenridge.db").info(
            "Database update %s -> %s (app %s): copy made first: %s", version, head, APP_VERSION, copy
        )

    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as connection:
            # SQLite remakes a table by dropping the old one; with foreign keys on, that would also delete
            # every row pointing to it. The switch only works outside a transaction, so it is set first.
            set_foreign_keys(connection, False)
            try:
                with connection.begin():
                    config.attributes["connection"] = connection
                    if has_tables:
                        command.upgrade(config, "head")
                    else:
                        # A new database: create_all() made it as the newest version, so it is only marked
                        # as up to date; replaying every old update one by one would only make start-up slow.
                        command.stamp(config, "head")
            finally:
                set_foreign_keys(connection, True)
    except Exception as exc:
        message = update_failed(version, head, copy, exc)
        logging.getLogger("tokenridge.db").error(message)
        raise RuntimeError(message) from exc
    reclaim_space_setup()


def reclaim_space_setup() -> None:
    """SQLite keeps the space of deleted rows inside the file unless it is set to give it back. New files
    start so (the connect pragmas); an older file is switched once, which needs one VACUUM: it rewrites the
    file (as much free disk as the file's size, a minute or more for gigabytes). If it cannot be done now, the
    app runs on and tries again at the next start."""
    if not IS_SQLITE:
        return  # PostgreSQL reuses the space by itself (autovacuum)
    with engine.connect() as connection:
        if connection.exec_driver_sql("PRAGMA auto_vacuum").scalar() == 2:  # 2 = INCREMENTAL
            return
        log.info("SQLite file: switching to give deleted space back (one VACUUM, can take a while)")
        try:
            connection.exec_driver_sql("PRAGMA auto_vacuum=INCREMENTAL")
            connection.exec_driver_sql("VACUUM")
        except Exception as exc:
            log.warning("SQLite VACUUM not done (%s); the file keeps its free space until the next start", exc)


def reclaim_space() -> None:
    """Give the space of deleted rows back to the disk (SQLite; the hourly clean-up)."""
    if not IS_SQLITE:
        return
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute("PRAGMA incremental_vacuum")
        cursor.fetchall()  # SQLite frees one page per row it steps through
        raw.commit()
    finally:
        raw.close()


def set_foreign_keys(connection, on: bool) -> None:
    """SQLite only. Ends the statement's own transaction at once, as the switch is ignored inside one."""
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"PRAGMA foreign_keys={'ON' if on else 'OFF'}")
        connection.commit()


def update_failed(version: str | None, head: str, copy: Path | None, error: Exception) -> str:
    """Undo a failed update as far as it can, and say what state the data is in."""
    from . import backup

    engine.dispose()  # close every connection before the file is replaced
    start = f"Database update {version} -> {head} failed ({error})."
    if copy is not None:
        try:
            backup.restore(copy, backup.sqlite_file(str(engine.url)))
            return f"{start} The data was put back as it was before, from {copy}. Use the previous app version, or fix the cause and start again."
        except Exception as exc:
            return f"{start} The copy could not be put back ({exc}). {backup.restore_steps(copy.name)}"
    with engine.connect() as connection:
        now_version = migration_versions(connection)[0]
    if now_version == version:
        return f"{start} It was rolled back: the data is as it was before. Use the previous app version, or fix the cause and start again."
    return f"{start} The database is now at version {now_version}: restore your own backup before starting again."
