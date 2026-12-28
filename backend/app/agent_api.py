"""Routes that tokenridge-agent calls (/api/agent/...). Never used by people.

The agent only makes outgoing calls: it signs up with its sign-up token, then keeps asking for work
(the app holds that request open up to POLL_SECONDS). A run job carries what the run needs, the
endpoint's API key included, and a job token that the agent uses for the run's progress, stages and
result; the token ends with the run. User sign-in (cookie or Basic) is never accepted here, and the
agent key and job tokens are never accepted on user routes (auth.current_user does not read them).
"""

import asyncio
import logging
import threading
import time
from collections import deque
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from . import (
    agents,
    audit,
    engines,
    pictures,
    prompt_store,
    settings_store,
    stats,
    tls,
    tool_access,
    tool_commands,
    vllm_metrics,
)
from .auth import drop_old_failures
from .db import (
    Agent,
    CaCert,
    Endpoint,
    Kubeconfig,
    MetricSample,
    PromptImage,
    RequestResult,
    Run,
    SessionDep,
    SessionLocal,
    Stage,
    now,
)
from .dispatch import dispatcher

log = logging.getLogger("tokenridge.agent_api")

router = APIRouter(prefix="/api/agent")

POLL_SECONDS = 30.0  # how long "any work for me?" waits before answering "nothing"
POLL_STEP_SECONDS = 1.0
MAX_BODY_BYTES = 64 * 1024 * 1024  # a stage with many request rows, or a job with a huge prompt set


# ------------------------------------------------------------------ who is calling


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def caller_address(request: Request) -> str:
    return request.client.host if request.client else ""


def current_agent(request: Request, db: SessionDep) -> Agent:
    agent = agents.agent_for_key(db, bearer_token(request))
    if agent is None:
        raise HTTPException(401, "Unknown or turned-off agent")
    agent.last_contact_at, agent.last_address = now(), caller_address(request)[:64]
    db.commit()
    return agent


def running_job(run_id: int, request: Request, db: SessionDep) -> Run:
    """The run of a valid job token. 410 when that job is over (finished, cancelled, failed), so the
    agent stops it; 401 for any other token. The token's hash is stored on the run, so an app restart
    does not end the job."""
    run = db.get(Run, run_id)
    state = dispatcher.job_token_state(run, bearer_token(request))
    if state == "unknown":
        raise HTTPException(401, "Unknown job token")
    if state == "ended":
        dispatcher.forget(run_id)
        raise HTTPException(410, "This run is no longer running")
    dispatcher.touch(run_id)
    db.commit()  # the connection goes back before the route waits for a worker thread
    return run


CurrentAgent = Annotated[Agent, Depends(current_agent)]
JobRun = Annotated[Run, Depends(running_job)]


def not_too_big(request: Request) -> None:
    if int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
        raise HTTPException(413, "Too large")


# ------------------------------------------------------------------ sign-up


class RegisterIn(BaseModel):
    token: str = Field("", max_length=200)
    versions: dict = {}
    fresh: bool = True  # False: the same agent process renews its key (keeps the run it is running)
    # Only with the shared AGENT_SIGNUP_TOKEN: the agent's name (empty = "agent").
    name: str = Field("", max_length=200)


# Failed agent sign-ups, per address, apart from the people's sign-in lockout (auth.py): a leftover
# agent with an old token must neither block other agents nor lock people out.
SIGNUP_FAILURES = 20
SIGNUP_WINDOW_S = 15 * 60
_signup_failures: dict[str, deque[float]] = {}
_signup_lock = threading.Lock()


def _signup_failures_now(address: str) -> int:
    """Wrong sign-up tokens from this address in the window (a check keeps nothing)."""
    clock = time.monotonic()
    times = _signup_failures.get(address, deque())
    while times and clock - times[0] > SIGNUP_WINDOW_S:
        times.popleft()
    return len(times)


def _remember_signup_failure(address: str) -> None:
    clock = time.monotonic()
    drop_old_failures(_signup_failures, clock, SIGNUP_WINDOW_S)
    _signup_failures.setdefault(address, deque()).append(clock)


def forget_signup_failures() -> None:
    """For tests: start with no failed agent sign-ups."""
    with _signup_lock:
        _signup_failures.clear()


@router.post("/register")
def register(request: Request, db: SessionDep, body: RegisterIn | None = None):
    """Exchange a sign-up token for a fresh agent key (the old key stops working)."""
    body = body or RegisterIn()
    address = caller_address(request)
    with _signup_lock:
        if _signup_failures_now(address) >= SIGNUP_FAILURES:
            raise HTTPException(429, "Too many wrong sign-up tokens from this address: try again later")
    try:
        agent, key = agents.register(db, body.token, address, body.versions, body.name)
    except agents.NameInUse as exc:
        db.rollback()
        raise HTTPException(
            409,
            f'An agent named "{exc}" is already connected from another machine: give this one its own name '
            "(TOKENRIDGE_AGENT_NAME) or its own sign-up token",
        ) from exc
    except agents.AgentTurnedOff:
        db.rollback()
        raise HTTPException(403, "This agent is turned off (Settings -> Agents)") from None
    except PermissionError:
        with _signup_lock:
            _remember_signup_failure(address)
        db.rollback()
        audit.record("", "Agent sign-up failed: unknown sign-up token", address=address, category="agent_sign_ups")
        raise HTTPException(401, "Unknown sign-up token") from None
    if body.fresh:
        dispatcher.agent_restarted(db, agent)  # a new agent process: what the old one ran is gone
    db.commit()
    audit.record(
        f"agent {agent.name}",
        "Agent signed up",
        "agent",
        agent.id,
        agent.name,
        address=address,
        category="agent_sign_ups",
    )
    return {"agent_id": agent.id, "name": agent.name, "key": key}


@router.post("/sign-off", status_code=204)
def sign_off(agent: CurrentAgent, request: Request, db: SessionDep):
    """The agent is stopping (docker stop, an upgrade): its key ends and it shows offline, so the agent
    that replaces it can sign up at once, even from another address. A run it was running fails."""
    dispatcher.agent_restarted(db, agent, "The agent was stopped during this run")
    agents.sign_off(db, agent)
    db.commit()
    audit.record(
        f"agent {agent.name}",
        "Agent signed off",
        "agent",
        agent.id,
        agent.name,
        address=caller_address(request),
        category="agent_sign_ups",
    )
    return Response(status_code=204)


# ------------------------------------------------------------------ work


@router.get("/jobs/next")
async def next_job(agent: CurrentAgent, kind: Annotated[str, Query(pattern="^(any|run|check)$")] = "any"):
    """A check or a run for this agent, or 204 after POLL_SECONDS with nothing to do. The agent asks
    for checks on their own (kind=check) too, so it answers checks while a run is going."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + POLL_SECONDS
    while True:
        check = dispatcher.take_check(agent.id) if kind != "run" else None
        if check:
            return check
        job = await asyncio.to_thread(claim_run, agent.id) if kind != "check" else None
        if job:
            return job
        if loop.time() >= deadline:
            return Response(status_code=204)
        await asyncio.sleep(min(POLL_STEP_SECONDS, max(0.0, deadline - loop.time())))


def trusted_pems(db: Session) -> list[str]:
    """CAs from Settings -> Trusted certificates and from the app's certs folder."""
    pems = list(db.scalars(select(CaCert.pem)))
    if tls.CA_CERTS_DIR.is_dir():
        for file in sorted(tls.CA_CERTS_DIR.iterdir()):
            if file.suffix.lower() in (".pem", ".crt", ".cer"):
                pems.append(file.read_text())
    return pems


def endpoint_job(db: Session, endpoint: Endpoint, give_up_minutes: int | None = None) -> dict:
    """What an agent needs to reach an endpoint (the API key only in memory, never stored).
    give_up_minutes: the run's own time; None = the default. Never longer than a run may take."""
    limits = settings_store.get_setting(db, "pauses")
    give_up = give_up_minutes or limits["give_up_minutes"]
    if limits["max_run_minutes"]:
        give_up = min(give_up, limits["max_run_minutes"])
    metrics_url = endpoint.metrics_url or vllm_metrics.default_metrics_url(endpoint.base_url)
    return {
        "base_url": endpoint.base_url.rstrip("/"),
        "metrics_url": metrics_url,
        "api_key": endpoint.api_key or "",
        "metrics_api_key": vllm_metrics.metrics_key(endpoint.api_key or "", endpoint.base_url, metrics_url),
        "tls_verify": endpoint.tls_verify,
        "ca_pems": trusted_pems(db),
        "model": endpoint.model,
        "give_up_minutes": give_up,
        "max_run_minutes": limits["max_run_minutes"],
    }


def task_job(db: Session, task: dict, limits: dict) -> dict:
    """One kubectl / helm / curl or bash task as the agent gets it: the checked words, the kubeconfig text
    (only for the task that uses it), and its time limit capped by the longest custom task time.
    `problem` is set when the task cannot run (its kubeconfig was removed, or it is no longer allowed)."""
    longest = limits["max_wait_minutes"]
    problem, words, kubeconfig = "", [], None
    try:
        words = tool_commands.check(task["tool"], task["line"], task.get("skip_cert_check", False))
    except tool_commands.CommandRefused as exc:
        problem = f"No longer allowed: {exc}"
    wants_kubeconfig = task["tool"] in ("kubectl", "helm") or task.get("kubeconfig_id") is not None
    if wants_kubeconfig and not problem:
        stored = db.get(Kubeconfig, task.get("kubeconfig_id") or 0)
        if stored is None:
            problem = "Its kubeconfig was removed (Settings -> Kubeconfigs): pick another with Clone"
        else:
            kubeconfig = stored.content
    minutes = task.get("minutes") or limits["give_up_minutes"]
    return {
        "tool": task["tool"],
        "name": task.get("name") or "",
        "line": task["line"],
        "words": words,
        "kubeconfig": kubeconfig,
        "values": task.get("values") or "",
        "minutes": min(minutes, longest) if longest else minutes,
        "skip_cert_check": bool(task.get("skip_cert_check")),
        "continue_on_failure": bool(task.get("continue_on_failure")),
        "problem": problem,
    }


def claim_run(agent_id: int) -> dict | None:
    """The next run of this agent as a job (marked running), or None."""
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        run = dispatcher.next_run_for(db, agent) if agent else None
        if run is None:
            return None
        endpoint = db.get(Endpoint, run.endpoint_id) if run.endpoint_id else None
        engine = run.config.get("engine")
        refused = tool_access.refusal(db, run.created_by, tool_access.run_tasks(run))
        problem = (
            (refused if refused == tool_access.BASH_OFF else refused + f": {run.created_by} is not an admin")
            if refused
            else "Endpoint no longer exists"
            if not endpoint
            else ""
            if engine in engines.ADAPTERS
            else f"The engine '{engine}' is no longer available. Edit the suite and pick GuideLLM or AIPerf."
        )
        if problem:
            run.status, run.error, run.finished_at = "failed", problem, now()
            dispatcher.run_finished(db, run.id)
            return None
        job = {
            **endpoint_job(db, endpoint, run.give_up_minutes),
            "kind": "run",
            "run_id": run.id,
            "job_token": dispatcher.new_job_token(run),
            "engine": engine,
            "config": prompt_store.full_config(db, run.config),  # the texts themselves, as engines use them
            "model": run.model,
            **tasks_of(db, run),
        }
        db.commit()  # the token's hash
        log.info("run %s started on agent %s (%s)", run.id, agent.name, engine)
        return job


def tasks_of(db: Session, run: Run) -> dict:
    limits = settings_store.get_setting(db, "pauses")
    return {
        "tasks_before": [task_job(db, t, limits) for t in run.tasks_before or []],
        "tasks_after": [task_job(db, t, limits) for t in run.tasks_after or []],
    }


class TaskResultIn(BaseModel):
    """What a kubectl / helm / curl task did (output: the first 64 KB)."""

    when: Literal["before", "after"]
    index: int = Field(ge=0, le=50)
    status: Literal["ok", "failed", "stopped"]
    exit_code: int | None = None
    seconds: float = 0.0
    output: str = Field("", max_length=65_536)
    error: str = Field("", max_length=2000)


@router.post("/runs/{run_id}/tasks", status_code=204)
def task_result(body: TaskResultIn, run: JobRun, db: SessionDep):
    run = db.get(Run, run.id)
    saved = run.task_results or []
    if any(r.get("when") == body.when and r.get("index") == body.index for r in saved):
        return  # a retry after a lost answer: this task's result is already saved
    run.task_results = [*saved, body.model_dump()]
    db.commit()


@router.get("/runs/{run_id}/pictures/{picture_id}")
def run_picture(picture_id: int, run: JobRun, db: SessionDep):
    """A picture of this run's prompts (only those: the job token opens nothing else)."""
    if picture_id not in pictures.ids_of((run.config or {}).get("prompt_images")):
        raise HTTPException(404, "Not a picture of this run")
    picture = db.get(PromptImage, picture_id)
    if picture is None:
        raise HTTPException(404, "Picture not found")
    return Response(picture.data, media_type=picture.media_type)


class ProgressIn(BaseModel):
    progress: float = 0.0
    text: str = Field("", max_length=300)
    stage: int = 0
    stages: int = 0


@router.post("/runs/{run_id}/progress")
def progress(body: ProgressIn, run: JobRun):
    """Live progress for the run page; the answer tells the agent to stop when the run was cancelled."""
    dispatcher.live[run.id] = body.model_dump()
    return {"cancel": dispatcher.is_cancelled(run.id)}


class ResultIn(BaseModel):
    offset_s: float
    ok: bool
    status_code: int | None = None
    error: str = Field("", max_length=500)
    ttft_ms: float | None = None
    latency_ms: float | None = None
    itl_ms: float | None = None
    tokens_per_s: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class SampleIn(BaseModel):
    t: float
    data: dict


class StageIn(BaseModel):
    repetition: int
    level: int  # a concurrency, or for KV cache filling a count of unique prompts
    metrics: dict  # request results, measured by the engine
    server: dict  # vLLM server metrics, kept apart
    results: list[ResultIn] = []
    samples: list[SampleIn] = []


def already_saved(db: Session, run_id: int, body: StageIn) -> bool:
    """The same level with the same numbers is already saved (the agent sends a level again when the
    answer to its first try was lost)."""
    query = select(Stage.metrics).where(
        Stage.run_id == run_id, Stage.repetition == body.repetition, Stage.concurrency == body.level
    )
    return any(metrics == body.metrics for metrics in db.scalars(query))


def insert_rows(db: Session, table: type, rows: list[dict]) -> None:
    """All rows in one statement: about 5 times faster than one object per row, so a big level holds
    the database's write lock for less time (100,000 requests: 0.8 s instead of 4 s)."""
    if rows:
        db.execute(insert(table), rows)


@router.post("/runs/{run_id}/stages", status_code=204, dependencies=[Depends(not_too_big)])
def add_stage(body: StageIn, run: JobRun, db: SessionDep):
    if already_saved(db, run.id, body):
        return  # a retry after a lost answer: the level is saved once
    stage = Stage(
        run_id=run.id, repetition=body.repetition, concurrency=body.level, metrics=body.metrics, vllm=body.server
    )
    db.add(stage)
    db.flush()
    ids = {"run_id": run.id, "stage_id": stage.id}
    insert_rows(db, RequestResult, [{**r.model_dump(), **ids} for r in body.results])
    insert_rows(db, MetricSample, [{"t": s.t, "data": s.data, **ids} for s in body.samples])
    db.commit()
    log.info(
        "run %s: level %s repetition %s saved (%s requests)", run.id, body.level, body.repetition, len(body.results)
    )


class FinishIn(BaseModel):
    status: str = Field(pattern="^(completed|failed|cancelled)$")
    error: str = Field("", max_length=2000)
    engine_version: str = Field("", max_length=40)
    reproduce: dict | None = None
    kv_cache: dict | None = None


@router.post("/runs/{run_id}/finish", status_code=204)
def finish(body: FinishIn, run: JobRun, db: SessionDep):
    """The run ended on the agent: its summary is made here from the stages it sent."""
    engine = run.config.get("engine")
    cache_test = engines.is_cache_test(run.config)
    stages = [
        {
            "concurrency": s.concurrency,
            "repetition": s.repetition,
            "values": s.metrics,
            "server": vllm_metrics.flatten(s.vllm),
            "server_restarted": bool((s.vllm or {}).get("restarted")),
        }
        for s in sorted(run.stages, key=lambda s: s.id)
    ]
    failed = [
        {"error": e, "ok": False}
        for e in db.scalars(
            select(RequestResult.error).where(RequestResult.run_id == run.id, RequestResult.ok.is_(False))
        )
    ]
    run.status, run.error, run.finished_at = body.status, body.error, now()
    run.summary = {
        "by_concurrency": stats.summarize_by_concurrency(stages, cold_warm=cache_test),
        "top_errors": stats.top_errors(failed),
        "engine": engine,
        "engine_label": engines.ENGINE_LABELS.get(engine, engine),
        "engine_version": body.engine_version or engines.engine_version(engine),
        "reproduce": body.reproduce,
    }
    if cache_test:
        run.summary["kv_cache"] = body.kv_cache  # {"tokens", "prefix_caching"} or None
    db.commit()
    log.info("run %s ended: %s%s", run.id, body.status, f" ({body.error[:200]})" if body.error else "")
    dispatcher.run_finished(db, run.id)


# ------------------------------------------------------------------ endpoint checks


@router.post("/checks/{check_id}/result", status_code=204, dependencies=[Depends(not_too_big)])
async def check_result(check_id: int, body: dict, agent: CurrentAgent):
    # async: the waiting check route lives on the event loop, so its answer is set there too
    if not dispatcher.check_answered(check_id, agent.id, body):
        raise HTTPException(404, "No such check for this agent (it may have timed out)")
