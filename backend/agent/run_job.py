"""One run on the agent: the endpoint check and warm-up, every stage with the engine, and around
each stage the server's /metrics page if the suite asks for it. Each finished stage goes to the app
at once; nothing is kept here after the run.

Request results (measured by the engine) and server metrics (reported by vLLM) stay apart.

A run is a list of stages. A stage is one repetition at one concurrency level:
  for repetition in 1..N:
      for concurrency in levels:
          the engine keeps `concurrency` requests in flight until the request
          count (or the time limit) is reached
Load type "KV cache filling" turns this around (engines.stage_plan): for every count of unique
prompts, all its repetitions; repetition 1 is cold, later ones warm (the same tagged prompts).
"""

import asyncio
import base64
import logging
import os
import random
import shutil
import tempfile
import time
from pathlib import Path

import httpx

from app import engines, tls, vllm_metrics

from . import tool_task
from .client import AppClient, JobGone

log = logging.getLogger("tokenridge.agent.run")

PROGRESS_SECONDS = 2.0  # how often the run page's progress is sent while a stage runs
NO_CERTS_DIR = Path("/nonexistent")  # the agent trusts only the CAs that come with the job
CHECK_RETRY_SECONDS = 5.0  # the endpoint check is tried again this often, until the give-up time
MINUTE_S = 60.0


class Cancelled(Exception):
    pass


class TooLong(Exception):
    """The run went over the longest endpoint task time (Settings -> Tasks)."""


def vllm_settings(config: dict) -> dict:
    """Server-metrics settings of a suite. Older suites only had scrape_interval_s."""
    defaults = {
        "enabled": True,
        "interval_s": config.get("scrape_interval_s", 1.0),
        "metrics": vllm_metrics.DEFAULT_METRICS,
    }
    return {**defaults, **(config.get("vllm") or {})}


class Job:
    """What one run shares between its parts: the app connection, progress and the stop flags."""

    def __init__(self, job: dict, client: AppClient):
        self.run_id, self.token = job["run_id"], job["job_token"]
        self.client = client
        self.live = {"progress": 0.0, "text": "Starting", "stage": 0, "stages": 0}
        self.cancelled = False  # the app said so
        self.gone = False  # the app no longer knows this job
        # The longest endpoint task time; 0 or missing = no limit. It counts from the endpoint check
        # on (start_clock), not the kubectl / helm / curl tasks before it (they have their own limits).
        self.max_minutes = job.get("max_run_minutes") or 0
        self.deadline: float | None = None

    def start_clock(self) -> None:
        if self.max_minutes:
            self.deadline = time.monotonic() + self.max_minutes * MINUTE_S

    def over_time(self) -> bool:
        return self.deadline is not None and time.monotonic() >= self.deadline

    def stopped(self) -> bool:
        return self.cancelled or self.gone or self.over_time()

    def check_gone(self) -> None:
        if self.gone:
            raise JobGone(f"run {self.run_id}")

    def check_cancel(self) -> None:
        self.check_gone()
        if self.cancelled:
            raise Cancelled()
        if self.over_time():
            unit = "minute" if self.max_minutes == 1 else "minutes"
            raise TooLong(f"The run took longer than the longest endpoint task time ({self.max_minutes} {unit})")

    async def report_progress(self) -> None:
        """Sends progress every PROGRESS_SECONDS until stopped; learns about a cancel from the answer."""
        while not self.gone:
            try:
                self.cancelled = await self.client.progress(self.run_id, self.token, self.live) or self.cancelled
            except JobGone:
                self.gone = True
                return
            except Exception as exc:  # unreachable app, a proxy page...: keep going, try again
                log.warning("progress of run %s not sent: %s", self.run_id, exc)
            await asyncio.sleep(PROGRESS_SECONDS)


async def run(job: dict, client: AppClient, endpoint_transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Runs the job and sends its stages and result. Returns quietly when the app ends the job."""
    state = Job(job, client)
    config, engine = job["config"], job["engine"]
    plan = engines.stage_plan(config)
    state.live["stages"] = len(plan)
    reporter = asyncio.create_task(state.report_progress())
    work_dir = Path(tempfile.mkdtemp(prefix="run-", dir=engines.work_folder()))
    result = {"status": "completed", "error": "", "engine_version": engines.engine_version(engine)}
    try:
        context = engines.StageContext(
            config,
            job["model"],
            job["base_url"],
            job["api_key"],
            job["tls_verify"],
            engines.write_ca_bundle(work_dir, job["ca_pems"], NO_CERTS_DIR),
            is_cancelled=state.stopped,
        )
        context.picture_paths = await download_pictures(state, config, work_dir / "pictures")
        verify = tls.verify_setting(job["tls_verify"], job["ca_pems"])
        async with httpx.AsyncClient(verify=verify, transport=endpoint_transport) as endpoint:
            try:
                tools_ca = tool_task.ca_bundle_for_tools(
                    work_dir, os.getenv("TOKENRIDGE_CA_FILE", "").strip(), job["ca_pems"]
                )
                await run_tasks(state, job.get("tasks_before") or [], "before", tools_ca)
                state.start_clock()
                result["kv_cache"] = await run_stages(state, job, context, endpoint, plan)
                state.deadline = None  # the tasks after it have their own limits
                await run_tasks(state, job.get("tasks_after") or [], "after", tools_ca)
            except Cancelled:
                result["status"] = "cancelled"
            except TooLong as exc:
                result["status"], result["error"] = "failed", str(exc)
            except JobGone:
                raise
            except Exception as exc:
                result["status"], result["error"] = "failed", f"{type(exc).__name__}: {exc}"[:2000]
        result["reproduce"] = context.reproduce
        state.check_gone()
        await client.finish(state.run_id, state.token, result)
    except JobGone:
        log.info("run %s: the app ended this job", state.run_id)
    finally:
        reporter.cancel()
        shutil.rmtree(work_dir, ignore_errors=True)


async def download_pictures(state: "Job", config: dict, folder: Path) -> dict[int, Path]:
    """The pictures of the run's prompts, fetched once before the first stage: id -> file."""
    ids = sorted({picture_id for ids in config.get("prompt_images") or [] for picture_id in ids or []})
    if not ids:
        return {}
    folder.mkdir(parents=True, exist_ok=True)
    paths = {}
    for picture_id in ids:
        data, media_type = await state.client.picture(state.run_id, state.token, picture_id)
        paths[picture_id] = await asyncio.to_thread(engines.write_picture, folder, picture_id, data, media_type)
    return paths


def task_preview(task: dict) -> str:
    """The command line, or for a bash script its name or first line."""
    if task["tool"] != "bash":
        return task["line"]
    first = next((line.strip() for line in task["line"].splitlines() if line.strip()), "")
    return task.get("name") or first


async def run_tasks(state: Job, tasks: list[dict], when: str, ca_bundle: Path) -> None:
    """The kubectl / helm / curl tasks before or after the run, in order. A failed one stops the run
    unless it has "Continue on failure"."""
    for index, task in enumerate(tasks):
        title = task.get("name") or task["tool"]
        state.live["text"] = f"Task: {task['tool']} {task_preview(task)}"[:200]
        result = await tool_task.run(task, ca_bundle, state.check_cancel)
        await state.client.task_result(state.run_id, state.token, {"when": when, "index": index, **result})
        if result["status"] != "ok" and not task.get("continue_on_failure"):
            raise RuntimeError(f'Task "{title}" failed: {result["error"]}')


async def run_stages(state: Job, job: dict, context, endpoint: httpx.AsyncClient, plan) -> dict | None:
    """The endpoint check, warm-up and every stage. Returns the KV cache size for KV cache filling."""
    config, model, base_url = job["config"], job["model"], job["base_url"]
    headers = {"Authorization": f"Bearer {job['api_key']}"} if job["api_key"] else {}
    cache_test = engines.is_cache_test(config)
    live = state.live
    run_start = time.perf_counter()

    # 1. Check the endpoint answers (trying again until its give-up time), and warm it up.
    live["text"] = "Checking endpoint"
    await check_endpoint_until(state, endpoint, config, model, base_url, headers, job.get("give_up_minutes") or 0)
    if context.picture_paths:
        live["text"] = "Checking the model reads pictures"
        await check_pictures(endpoint, config, model, base_url, headers, context.picture_paths)
    # KV cache filling: the size of the server's KV cache in tokens, to show each count as a share
    # of it (None when /metrics does not report it).
    metrics_headers = vllm_metrics.metrics_headers(job)
    kv_cache = await vllm_metrics.kv_cache_size(endpoint, job["metrics_url"], metrics_headers) if cache_test else None
    for i in range(config.get("warmup_requests", 0)):
        live["text"] = f"Warm-up {i + 1}/{config['warmup_requests']}"
        await send_check_request(endpoint, config, model, base_url, headers, prompt_number=i)
        state.check_cancel()

    # 2. Every stage.
    for index, (repetition, level) in enumerate(plan):
        # This stage's tags and prompt order, made from the run's seed (memory only): new tags every
        # repetition, or every level and repetition when "Each level has different
        # tags" is on; a new order every stage when "Randomized prompt order" is on.
        # KV cache filling: new tags for every count, the same for its repetitions.
        context.set_stage(repetition, level)
        concurrency = engines.stage_concurrency(config, level)
        live.update(
            stage=index + 1,
            text=(
                f"{level:,} unique prompts, repetition {repetition}/{config['repetitions']}"
                f" ({'cold' if repetition == 1 else 'warm'})"
                if cache_test
                else f"Repetition {repetition}/{config['repetitions']}, concurrency {concurrency}"
            ),
        )
        stage = await run_stage(
            state, job, context, endpoint, headers, repetition, level, concurrency, index, len(plan), run_start
        )
        await state.client.send_stage(state.run_id, state.token, stage)
        failed = [r for r in stage["results"] if not r["ok"]]
        # A stage where nothing worked means the endpoint is broken: stop early.
        if stage["results"] and len(failed) == len(stage["results"]):
            where = f"{level:,} unique prompts" if cache_test else f"concurrency {concurrency}"
            raise RuntimeError(f"Every request failed at {where}: {failed[0]['error']}")
        state.check_cancel()
        await asyncio.sleep(config["cooldown_s"])
    return kv_cache


async def run_stage(
    state: Job, job: dict, context, endpoint, headers, repetition, level, concurrency, index, total, run_start
) -> dict:
    """One stage. `level` is what the stage is stored under (a concurrency, or for KV cache filling
    the count of unique prompts); `concurrency` is how many requests run at once."""
    config, live = context.config, state.live
    settings = vllm_settings(config)
    wanted = set(settings["metrics"])
    read_server = settings["enabled"] and bool(wanted)
    by_time = config["load_mode"] == "duration"
    samples: list[dict] = []
    metrics_url = job["metrics_url"]
    metrics_headers = vllm_metrics.metrics_headers(job)

    async def read_metrics():
        if not read_server:
            return None
        return await vllm_metrics.scrape(endpoint, metrics_url, metrics_headers, wanted)

    before = await read_metrics()
    stage_start = time.perf_counter()

    async def sampler():
        """Read the server metrics every interval, and update progress, while the load runs."""
        while True:
            await asyncio.sleep(settings["interval_s"] if read_server else 1.0)
            elapsed = time.perf_counter() - stage_start
            if by_time:
                live["progress"] = (index + min(1.0, elapsed / config["duration_seconds"])) / total
            if before:
                snapshot = await read_metrics()
                if snapshot:
                    snapshot["t"] = time.perf_counter() - run_start
                    samples.append(snapshot)

    sampler_task = asyncio.create_task(sampler())
    try:
        metrics, results = await engines.run_external_stage(job["engine"], context, concurrency)
    finally:
        sampler_task.cancel()
    if not metrics:  # cancelled while the tool was running
        state.check_cancel()
        raise Cancelled()
    # A level ends only when its requests have finished or timed out on the server too.
    await wait_for_server_idle(endpoint, metrics_headers, metrics_url, config, live, state.check_cancel)
    after = await read_metrics()
    live["progress"] = (index + 1) / total
    # Rates use the time the engine itself measured (tools need a few seconds to start).
    server = (
        vllm_metrics.stage_delta(before, after, samples, metrics["duration_s"])
        if read_server
        else {"available": False, "disabled": True}
    )
    return {
        "repetition": repetition,
        "level": level,
        "metrics": metrics,
        "server": server,
        "results": results,
        "samples": [
            {"t": s["t"], "data": timeline_point(s, samples[i - 1] if i else before)} for i, s in enumerate(samples)
        ],
    }


async def wait_for_server_idle(endpoint, headers, metrics_url, config, live, check_cancel) -> None:
    """Wait until vLLM reports no running and no waiting requests, so the next level or repetition
    never starts while this one's requests are still on the server. At most the suite's request
    timeout (a request taking longer counts as timed out anyway). Servers without a readable
    /metrics page are not waited for."""
    deadline = time.perf_counter() + config["request_timeout_s"]
    while True:
        busy = await vllm_metrics.requests_on_server(endpoint, metrics_url, headers)
        if not busy:  # 0, or None = cannot be read
            return
        if time.perf_counter() >= deadline:
            log.warning("server still had %s request(s) after the request timeout", busy)
            return
        live["text"] = f"Waiting for the server to finish this level's requests ({busy} left)"
        check_cancel()
        await asyncio.sleep(0.5)


def timeline_point(snapshot: dict, previous: dict) -> dict:
    """One point of the timeline chart: every recorded gauge, and the rate of every recorded
    counter since the previous sample (key "<name>.per_s")."""
    point = dict(snapshot["gauges"])
    seconds = snapshot["t"] - previous["t"] if "t" in previous else None
    if seconds:
        for name, value in snapshot["counters"].items():
            if name in previous["counters"]:
                point[f"{name}.per_s"] = (value - previous["counters"][name]) / seconds
    return point


async def check_endpoint_until(
    state: Job,
    endpoint: httpx.AsyncClient,
    config: dict,
    model: str,
    base_url: str,
    headers: dict,
    give_up_minutes: int,
) -> None:
    """The first check of the endpoint, tried every CHECK_RETRY_SECONDS until it answers or its
    give-up time is over (0 = one try, as from apps before the give-up time). Cancel stops it."""
    deadline = time.monotonic() + give_up_minutes * MINUTE_S
    while True:
        try:
            await send_check_request(endpoint, config, model, base_url, headers)
            return
        except RuntimeError as exc:
            if time.monotonic() >= deadline:
                if not give_up_minutes:
                    raise
                unit = "minute" if give_up_minutes == 1 else "minutes"
                raise RuntimeError(f"The endpoint did not answer for {give_up_minutes} {unit}: {exc}") from exc
            state.live["text"] = "Waiting for the endpoint to answer"
        next_try = min(time.monotonic() + CHECK_RETRY_SECONDS, deadline)
        while time.monotonic() < next_try:
            state.check_cancel()
            await asyncio.sleep(min(0.2, CHECK_RETRY_SECONDS))


PICTURE_MEDIA_TYPES = {".jpg": "image/jpeg", ".png": "image/png"}


async def check_pictures(
    client: httpx.AsyncClient, config: dict, model: str, base_url: str, headers: dict, paths: dict[int, Path]
) -> None:
    """One request with the first prompt that has a picture, before the stages: a model that cannot read
    pictures fails here with a plain message, not with every request of the first stage."""
    row = next(i for i, ids in enumerate(config["prompt_images"]) if ids)
    path = paths[config["prompt_images"][row][0]]
    data = base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode()
    picture = {"type": "image_url", "image_url": {"url": f"data:{PICTURE_MEDIA_TYPES[path.suffix]};base64,{data}"}}
    content = [picture, {"type": "text", "text": config["prompts"][row]}]
    body = {**config["extra_body"], "model": model, "max_tokens": 1, "messages": [{"role": "user", "content": content}]}
    try:
        response = await client.post(
            base_url + "/chat/completions", json=body, headers=headers, timeout=config["request_timeout_s"]
        )
    except Exception as exc:
        raise RuntimeError(f"Picture check failed: {type(exc).__name__}: {exc}") from exc
    if response.status_code != 200:
        raise RuntimeError(
            "The model did not take a picture. These prompts have pictures, so the endpoint needs a model "
            f"that reads pictures (a vision model). The server answered HTTP {response.status_code}: "
            f"{response.text[:300]}"
        )


async def send_check_request(
    client: httpx.AsyncClient, config: dict, model: str, base_url: str, headers: dict, prompt_number: int = 0
) -> None:
    """One plain request with the suite's settings: checks the endpoint works before the engine
    starts, and is also used for warm-up. Raises when the endpoint fails."""
    prompt = config["prompts"][prompt_number % len(config["prompts"])]
    if config.get("unique_prompts"):
        # Its own tag, so warm-up does not put the measured prompts into the prefix cache.
        prompt = engines.tag_prompt(engines.make_tag(random.Random()), prompt)
    body = {"model": model, "max_tokens": config["max_tokens"], "temperature": config["temperature"]}
    if config["api_mode"] == "chat":
        messages = [{"role": "system", "content": config["system_prompt"]}] if config["system_prompt"] else []
        body["messages"] = messages + [{"role": "user", "content": prompt}]
        url = base_url + "/chat/completions"
    else:
        body["prompt"] = prompt
        url = base_url + "/completions"
    body.update(config["extra_body"])
    try:
        response = await client.post(url, json=body, headers=headers, timeout=config["request_timeout_s"])
    except Exception as exc:
        raise RuntimeError(f"Endpoint check failed: {type(exc).__name__}: {exc}") from exc
    if response.status_code != 200:
        raise RuntimeError(f"Endpoint check failed: HTTP {response.status_code}: {response.text[:300]}")
