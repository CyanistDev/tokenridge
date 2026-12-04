"""Planned tests: start a suite at a later time, once or repeating.

A background task looks every few seconds for schedules whose time has come,
creates the runs exactly like the "New run" button does, and puts them in the queue.
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta

from croniter import croniter
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, pictures, settings_store, storage, tool_access
from .db import Agent, Endpoint, PromptSet, Run, Schedule, SessionLocal, Suite, SystemPrompt, now

log = logging.getLogger("tokenridge.scheduling")
CHECK_EVERY_SECONDS = 10
CLEANUP_EVERY_SECONDS = 3600
REPEATS = ("once", "hourly", "daily", "weekly", "custom")


def resolve_prompts(db: Session, config: dict) -> dict:
    """The texts a suite sends, as they are now, so a run keeps its own copy:
    - prompt sets: every prompt of each set, set by set, in config["prompts"], in the order the suite
      lists the sets, and their pictures in config["prompt_images"] (one list of picture ids per prompt;
      left out when no prompt has one, so text-only configs stay as they were);
    - a saved system prompt: its text in config["system_prompt"] and its name in
      config["system_prompt_name"]; "none" sends no system prompt."""
    config = resolve_system_prompt(db, config)
    if config.get("prompt_source") != "saved":
        return {key: value for key, value in config.items() if key != "prompt_images"}  # own prompts: text only
    ids = config.get("prompt_set_ids") or []
    sets = {s.id: s for s in db.scalars(select(PromptSet).where(PromptSet.id.in_(ids)))}
    chosen = [sets[i] for i in ids if i in sets]
    texts = [text for s in chosen for text in s.prompts]
    pictures = [picture_ids for s in chosen for picture_ids in pictures_per_prompt(s)]
    config = {key: value for key, value in config.items() if key != "prompt_images"}
    if any(pictures):
        config["prompt_images"] = pictures
    return {**config, "prompts": texts}


def pictures_per_prompt(prompt_set: PromptSet) -> list[list[int]]:
    """The picture ids of each prompt of a set ([] for a prompt without pictures)."""
    saved = prompt_set.prompt_images or []
    return [list(saved[i]) if i < len(saved) and saved[i] else [] for i in range(len(prompt_set.prompts))]


def system_prompt_source_of(config: dict) -> str:
    """The choice for a config that does not say it: a chosen saved one, else its own text, else none."""
    if config.get("system_prompt_id"):
        return "saved"
    text = config.get("system_prompt")
    if text and not isinstance(text, str):
        return "custom"  # not text (an AI proposal sent an object): the field check then says what is wrong
    return "custom" if (text or "").strip() else "none"


def resolve_system_prompt(db: Session, config: dict) -> dict:
    source = config.get("system_prompt_source")
    if source is None:  # a suite from before the choice
        source = system_prompt_source_of(config)
        config = {**config, "system_prompt_source": source}
    if source == "none":
        return {**config, "system_prompt": "", "system_prompt_name": ""}
    if source == "saved":
        saved = db.get(SystemPrompt, config.get("system_prompt_id") or 0)
        return {
            **config,
            "system_prompt": saved.text if saved else "",
            "system_prompt_name": saved.name if saved else "",
        }
    return {**config, "system_prompt_name": ""}  # custom: the suite's own text


def merge_fields(base: dict, extra: dict) -> dict:
    """Request fields of a variant on top of the suite's. Nested objects are merged, so a
    variant that sets {"chat_template_kwargs": {"enable_thinking": false}} keeps other
    chat_template_kwargs the suite sets. Anything else: the variant's value wins."""
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_fields(merged[key], value)
        else:
            merged[key] = value
    return merged


def fields_label(fields: dict) -> str:
    """A short label made from request fields, for an entry without a name:
    {"chat_template_kwargs": {"enable_thinking": false}} -> "enable_thinking=false"."""
    parts = []
    for key, value in fields.items():
        if isinstance(value, dict):
            parts.append(fields_label(value))
        else:
            parts.append(f"{key}={json.dumps(value)}")
    return ", ".join(p for p in parts if p)


def entry_label(entry: dict, endpoint: Endpoint, fields: dict, in_set: bool, several_endpoints: bool) -> str:
    """1. A run's label: the entry's own name, else one made from its fields. In a set over several
    endpoints, a made-up label also names the endpoint."""
    label = (entry.get("name") or "").strip()
    if label:
        return label
    made = fields_label(fields)
    if not in_set:
        return made
    return f"{endpoint.name} · {made}" if several_endpoints and made else made or endpoint.name


def make_runs(
    db: Session,
    suite: Suite,
    entries: list[dict],
    name: str,
    model: str,
    notes: str,
    username: str,
    agent: Agent | None = None,
) -> list[Run]:
    """Create the queued runs, one per entry of the endpoint list, in order.
    An entry is {"endpoint": Endpoint, "name": str, "fields": dict}; the same endpoint may come
    several times with different request fields. The caller commits and enqueues the runs.
    Each run keeps a copy of the suite settings and the prompt texts as they are now.
    Several entries form one set (group_id = id of the set's first run)."""
    config = resolve_prompts(db, suite.config)
    if not config["prompts"]:
        raise ValueError(f"Suite '{suite.name}' has no prompts (its saved prompts were deleted)")
    if config.get("prompt_images") and config.get("api_mode", "chat") != "chat":
        raise ValueError(f"Suite '{suite.name}' sends completions requests, but its prompts now have pictures")
    several_endpoints = len({entry["endpoint"].id for entry in entries}) > 1
    runs = []
    for entry in entries:
        endpoint, fields = entry["endpoint"], entry.get("fields") or {}
        run_model = model or endpoint.model
        if not run_model:
            raise ValueError(f"Endpoint '{endpoint.name}' has no model set")
        label = entry_label(entry, endpoint, fields, in_set=len(entries) > 1, several_endpoints=several_endpoints)
        # 2. The suite's request fields with the entry's on top.
        run_config = (
            {**config, "extra_body": merge_fields(config.get("extra_body") or {}, fields)} if fields else config
        )
        runs.append(
            Run(
                name=name[:200],
                notes=notes,
                suite_id=suite.id,
                suite_name=suite.name,
                endpoint_id=endpoint.id,
                endpoint_name=endpoint.name,
                endpoint_url=endpoint.base_url,
                model=run_model,
                created_by=username,
                variant=label[:80],
                config=run_config,
                pause_after=bool(entry.get("pause_after")),
                pause_minutes=entry.get("pause_minutes"),
                pause_name=entry.get("pause_name") or "",
                entry_fields=fields,
                continue_on_failure=bool(entry.get("continue_on_failure")),
                give_up_minutes=entry.get("give_up_minutes"),
                tasks_before=entry.get("tasks_before") or None,
                tasks_after=entry.get("tasks_after") or None,
                agent_id=agent.id if agent else None,
                agent_name=agent.name if agent else "",
            )
        )
        db.add(runs[-1])
    # 3. Several entries form a set, known by the id of its first run.
    if len(runs) > 1:
        db.flush()
        for run in runs:
            run.group_id = runs[0].id
    return runs


def schedule_entries(schedule: Schedule) -> list[dict]:
    """The endpoint list of a planned test; older tests only have endpoint ids."""
    return schedule.entries or [{"endpoint_id": i, "name": "", "fields": {}} for i in schedule.endpoint_ids]


def preset_cron(repeat: str, at: datetime) -> str:
    """The cron expression (UTC) of a preset, from its start time `at` (UTC):
    every hour at its minute, every day at its time, every week on its weekday at its time."""
    if repeat == "hourly":
        return f"{at.minute} * * * *"
    if repeat == "daily":
        return f"{at.minute} {at.hour} * * *"
    if repeat == "weekly":
        return f"{at.minute} {at.hour} * * {(at.weekday() + 1) % 7}"  # cron: 0 = Sunday
    raise ValueError(f"not a preset: {repeat}")


def clean_cron(expression: str) -> str:
    """One space between fields; raises ValueError when it is not a valid 5-field cron."""
    cleaned = " ".join(expression.split())
    if len(cleaned.split(" ")) != 5 or not croniter.is_valid(cleaned):
        raise ValueError(
            "Not a valid cron expression: 5 fields, minute hour day-of-month month day-of-week, "
            'for example "30 6 * * 1-5"'
        )
    return cleaned


def next_times(cron: str, after: datetime, count: int = 1) -> list[datetime]:
    """The next `count` times (UTC) of a cron expression after `after` (UTC)."""
    found = croniter(cron, after)
    return [found.get_next(datetime) for _ in range(count)]


def next_time(cron: str, after: datetime) -> datetime:
    """Next start of a repeating test that lies after `after`."""
    return next_times(cron, after)[0]


def schedule_cron(schedule: Schedule) -> str:
    """The cron of a repeating test; one stored before cron existed gets its preset's."""
    return schedule.cron or preset_cron(schedule.repeat, schedule.run_at)


def fill_schedule_crons() -> int:
    """Repeating tests planned before cron existed get the cron of their preset (once, at start-up)."""
    filled = 0
    with SessionLocal() as db:
        for schedule in db.scalars(select(Schedule).where(Schedule.repeat.in_(("hourly", "daily", "weekly")))):
            if not schedule.cron:
                schedule.cron = preset_cron(schedule.repeat, schedule.run_at)
                filled += 1
        db.commit()
    return filled


SKIPPED_TEXT = "Skipped: the app was not running at the planned time"


def fire_due_schedules(started_at: datetime | None = None) -> None:
    """Start every enabled schedule whose time has come.

    started_at = when the app started. A schedule whose time was before that was *missed*
    (the app was off). Settings -> Planned tests decides what happens to it:
      start - start it now
      wait  - start it N minutes after the app started (models may still be loading)
      skip  - do not start it; a repeating test moves on to its next time
    """
    with SessionLocal() as db:
        policy = settings_store.get_setting(db, "planned_tests")
        due = db.scalars(select(Schedule).where(Schedule.enabled, Schedule.run_at <= now())).all()
        for schedule in due:
            missed = started_at is not None and schedule.run_at < started_at
            if missed and policy["missed"] == "wait" and now() < started_at + timedelta(minutes=policy["wait_minutes"]):
                continue  # look again on the next check
            if missed and policy["missed"] == "skip":
                skip_missed_schedule(db, schedule)
            else:
                fire_schedule(db, schedule)


def skip_missed_schedule(db: Session, schedule: Schedule) -> None:
    schedule.last_error = SKIPPED_TEXT
    # last_run_at stays: nothing was started (the Planned page shows "not yet").
    if schedule.repeat == "once":
        schedule.enabled = False
    else:
        schedule.run_at = next_time(schedule_cron(schedule), now())
    db.commit()
    log.info("planned test %s skipped (missed while the app was off)", schedule.id)


def still_waiting(db: Session, schedule: Schedule) -> list[int]:
    """Runs from this repeating test's last start that have not started yet (for example, its agent is
    offline). A new start then waits, so the runs do not pile up (review of 2026-11-29)."""
    if schedule.repeat == "once" or not schedule.last_run_ids:
        return []
    waiting = select(Run.id).where(Run.id.in_(schedule.last_run_ids), Run.status == "queued")
    return list(db.scalars(waiting))


def skip_while_waiting(db: Session, schedule: Schedule, waiting: list[int]) -> None:
    schedule.last_error = (
        "Skipped: its runs from the last start (" + ", ".join(f"#{i}" for i in waiting) + ") have not started yet"
    )
    schedule.run_at = next_time(schedule_cron(schedule), now())
    db.commit()
    log.info("planned test %s skipped: runs %s still waiting", schedule.id, waiting)


def fire_schedule(db: Session, schedule: Schedule) -> None:
    waiting = still_waiting(db, schedule)
    if waiting:
        skip_while_waiting(db, schedule, waiting)
        return
    started_ids = []
    try:
        started_ids = start_schedule_runs(db, schedule)
        schedule.last_error = ""
    except ValueError as exc:
        schedule.last_error = str(exc)
        schedule.enabled = False
    # 3. Remember what happened and move to the next time (or finish).
    schedule.last_run_at = now()
    if started_ids:
        schedule.last_run_ids = started_ids
    if schedule.repeat == "once":
        schedule.enabled = False
    elif schedule.enabled:
        schedule.run_at = next_time(schedule_cron(schedule), now())
    db.commit()
    log.info("planned test %s fired: runs %s %s", schedule.id, started_ids, schedule.last_error)
    if started_ids:  # after the commit: SQLite allows one writer at a time
        audit.record(
            audit.PLANNED_TEST_USER,
            "Started planned test",
            "planned test",
            schedule.id,
            schedule.name,
            {"runs": started_ids},
            category="changes",
        )


def start_schedule_runs(db: Session, schedule: Schedule) -> list[int]:
    """The queued runs of one planned test; ValueError when it cannot start."""
    # 1. The suite and endpoints may have been deleted since the test was planned.
    suite = db.get(Suite, schedule.suite_id) if schedule.suite_id else None
    entries = [{**entry, "endpoint": db.get(Endpoint, entry["endpoint_id"])} for entry in schedule_entries(schedule)]
    if not suite or not all(entry["endpoint"] for entry in entries):
        raise ValueError("The suite or an endpoint of this planned test no longer exists")
    reason = tool_access.refusal(db, schedule.created_by, tool_access.entry_tasks(entries))
    if reason:
        raise ValueError(reason)
    # 2. Runs keep the test's name; the Date created column tells repeats apart.
    runs = make_runs(
        db,
        suite,
        entries,
        schedule.name,
        schedule.model,
        schedule.notes,
        f"{schedule.created_by} (planned)",
        agent=db.get(Agent, schedule.agent_id) if schedule.agent_id else None,
    )
    db.flush()
    return [run.id for run in runs]


def clean_old_details() -> None:
    """Delete old per-request details, as set in Settings -> Storage, and pictures nothing uses."""
    with SessionLocal() as db:
        keep_details_days = settings_store.get_setting(db, "storage")["keep_details_days"]
        keep_audit_days = settings_store.get_setting(db, "audit")["keep_days"]
        deleted = storage.delete_old_details(db, keep_details_days, now())
    if deleted["runs"]:
        log.info("storage clean-up: %s", deleted)
        audit.record(
            audit.STORAGE_USER,
            "Deleted request details of old runs",
            details={"runs": deleted["runs"]},
            category="changes",
        )
    audit.delete_older_than(keep_audit_days)
    with SessionLocal() as db:
        removed = pictures.remove_unused(db)
        db.commit()
    if removed:
        log.info("storage clean-up: %s unused pictures removed", removed)


async def scheduler_loop() -> None:
    started_at = now()  # tests due before this were missed while the app was off
    last_cleanup = None  # None: clean up on the first pass, then once an hour
    while True:
        try:
            await asyncio.to_thread(fire_due_schedules, started_at)
        except Exception:
            log.exception("scheduler check failed")
        # Once an hour: remove old per-request details (Settings -> Storage).
        # (The loop clock counts from the host's boot, so "0" would wait up to an hour after a reboot.)
        if last_cleanup is None or asyncio.get_running_loop().time() - last_cleanup >= CLEANUP_EVERY_SECONDS:
            last_cleanup = asyncio.get_running_loop().time()
            try:
                await asyncio.to_thread(clean_old_details)
            except Exception:
                log.exception("storage clean-up failed")
        await asyncio.sleep(CHECK_EVERY_SECONDS)
