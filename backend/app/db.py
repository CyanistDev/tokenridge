"""Database engine, session factory and table definitions."""

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    TypeDecorator,
    create_engine,
    event,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from . import secret_box
from .config import DATABASE_URL

IS_SQLITE = DATABASE_URL.startswith("sqlite")

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if IS_SQLITE else {},
    pool_pre_ping=True,
)

if IS_SQLITE:

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")  # readers do not block the writer
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def now() -> datetime:
    """Current UTC time, stored without tzinfo so SQLite and PostgreSQL agree."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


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
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class CaCert(Base):
    """CA certificate trusted by the app for all endpoints (Settings page)."""

    __tablename__ = "ca_certs"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    pem: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PromptSet(Base):
    """A named list of prompts that suites can use (Test suites -> Prompt sets tab).

    Built-in sets ship with the app (source = the benchmark, e.g. "MT-Bench") and are locked:
    they cannot be edited or deleted, only cloned into an editable copy. source "" = made by a user."""

    __tablename__ = "prompt_sets"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    prompts: Mapped[list] = mapped_column(JSON, default=list)  # the prompt texts, in sending order
    source: Mapped[str] = mapped_column(String(80), default="")
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class Prompt(Base):
    """Single saved prompts of older versions. At start-up each one is moved into a prompt
    set of its own (main.move_prompts_to_sets) and the row is removed; nothing else uses it."""

    __tablename__ = "prompts"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    text: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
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
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Runs started together from one endpoint list form a set; group_id is the id of the set's
    # first run. variant = the label of this entry (its name, or one made from its request fields).
    variant: Mapped[str] = mapped_column(String(80), default="")
    group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # "Pause after": when this run of a set ends, the next run of the set waits (status "paused")
    # until someone presses Continue or the maximum wait (Settings -> Pauses) is over.
    pause_after: Mapped[bool] = mapped_column(Boolean, default=False)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # when this run started to wait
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
    stage_id: Mapped[int] = mapped_column(ForeignKey("stages.id", ondelete="CASCADE"))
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
    stage_id: Mapped[int] = mapped_column(ForeignKey("stages.id", ondelete="CASCADE"))
    t: Mapped[float] = mapped_column(Float)  # seconds since run start
    data: Mapped[dict] = mapped_column(JSON)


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


def cap_names() -> int:
    """Cut run, suite, endpoint and planned-test names longer than NAME_MAX (from older versions).
    Suite and endpoint names must stay unique, so a cut name that is taken gets " 2", " 3"..."""
    changed = 0
    with SessionLocal() as db:
        for table, columns in (
            (Run, ("name", "suite_name", "endpoint_name")),
            (Schedule, ("name",)),
            (Suite, ("name",)),
            (Endpoint, ("name",)),
        ):
            taken = {row.name for row in db.scalars(select(table))} if table in (Suite, Endpoint) else set()
            for row in db.scalars(select(table)):
                for column in columns:
                    value = getattr(row, column) or ""
                    if len(value) <= NAME_MAX:
                        continue
                    cut = value[:NAME_MAX].rstrip()
                    if table in (Suite, Endpoint):
                        number = 2
                        while cut in taken:
                            cut = f"{value[: NAME_MAX - 3].rstrip()} {number}"
                            number += 1
                        taken.add(cut)
                    setattr(row, column, cut)
                    changed += 1
        db.commit()
    return changed


def upgrade_schema() -> None:
    """Bring the database up to date at start-up.

    1. create_all() creates tables that do not exist yet (a new database is then complete).
    2. Alembic runs the migrations in `app/migrations/versions/` that this database has not had
       yet (it remembers them in the table `alembic_version`). A change to an existing table is
       a new migration file there (the command that makes one is in `app/migrations/alembic.ini`).
    """
    from alembic import command
    from alembic.config import Config

    Base.metadata.create_all(engine)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
