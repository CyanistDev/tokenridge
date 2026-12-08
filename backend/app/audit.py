"""Audit log: who changed what, when and from where (the Audit log page, admins only).

One middleware (AuditTrail) writes a line for every API change that succeeded, from the route
table below: "Edited endpoint" with the endpoint's number and name. For users, groups, agents,
runs and settings it also compares the item before and after, so a permission change shows
old -> new. Sign-ins, the agents' sign-ups, planned tests and the storage clean-up are recorded
where they happen (record()). Secrets are never written: only that they changed.
"""

import hashlib
import json
import logging
import re
from contextvars import ContextVar
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from starlette.concurrency import run_in_threadpool
from starlette.routing import Match

from . import settings_store, sso
from .db import (
    Agent,
    AppSetting,
    AuditEvent,
    CaCert,
    Endpoint,
    Group,
    Kubeconfig,
    PromptSet,
    Run,
    Schedule,
    SessionLocal,
    Suite,
    SystemPrompt,
    User,
    now,
)

log = logging.getLogger("tokenridge.audit")

PLANNED_TEST_USER = "planned test"
STORAGE_USER = "storage clean-up"

# ---- route table

# (method, route) -> (action, kind of the item). Every changing route is here or in SKIPPED
# (test_audit checks that).
ROUTES: dict[tuple[str, str], tuple[str, str]] = {
    ("POST", "/api/auth/sign-out-everywhere"): ("Signed out everywhere", ""),
    ("POST", "/api/users"): ("Created user", "user"),
    ("PATCH", "/api/users/{user_id}"): ("Changed user", "user"),
    ("DELETE", "/api/users/{user_id}"): ("Deleted user", "user"),
    ("PUT", "/api/users/{user_id}/password"): ("Set the password of user", "user"),
    ("POST", "/api/groups"): ("Created group", "group"),
    ("PUT", "/api/groups/{group_id}"): ("Edited group", "group"),
    ("DELETE", "/api/groups/{group_id}"): ("Deleted group", "group"),
    ("PUT", "/api/settings/sso"): ("Changed settings: SSO", "settings"),
    ("POST", "/api/settings/ca-certs"): ("Added trusted certificate", "certificate"),
    ("DELETE", "/api/settings/ca-certs/{cert_id}"): ("Deleted trusted certificate", "certificate"),
    ("POST", "/api/kubeconfigs"): ("Added kubeconfig", "kubeconfig"),
    ("PUT", "/api/kubeconfigs/{kubeconfig_id}"): ("Edited kubeconfig", "kubeconfig"),
    ("DELETE", "/api/kubeconfigs/{kubeconfig_id}"): ("Deleted kubeconfig", "kubeconfig"),
    ("POST", "/api/endpoints"): ("Created endpoint", "endpoint"),
    ("PUT", "/api/endpoints/{endpoint_id}"): ("Edited endpoint", "endpoint"),
    ("DELETE", "/api/endpoints/{endpoint_id}"): ("Deleted endpoint", "endpoint"),
    ("POST", "/api/agents"): ("Added agent", "agent"),
    ("PUT", "/api/agents/{agent_id}"): ("Edited agent", "agent"),
    ("POST", "/api/agents/{agent_id}/signup-token"): ("Made a new sign-up token for agent", "agent"),
    ("DELETE", "/api/agents/{agent_id}"): ("Removed agent", "agent"),
    ("POST", "/api/prompt-sets"): ("Created prompt set", "prompt set"),
    ("PUT", "/api/prompt-sets/{set_id}"): ("Edited prompt set", "prompt set"),
    ("POST", "/api/prompt-sets/{set_id}/clone"): ("Cloned prompt set", "prompt set"),
    ("DELETE", "/api/prompt-sets/{set_id}"): ("Deleted prompt set", "prompt set"),
    ("POST", "/api/system-prompts"): ("Created system prompt", "system prompt"),
    ("PUT", "/api/system-prompts/{prompt_id}"): ("Edited system prompt", "system prompt"),
    ("POST", "/api/system-prompts/{prompt_id}/clone"): ("Cloned system prompt", "system prompt"),
    ("DELETE", "/api/system-prompts/{prompt_id}"): ("Deleted system prompt", "system prompt"),
    ("PUT", "/api/settings/suite-defaults"): ("Changed settings: suite defaults", "settings"),
    ("PUT", "/api/settings/storage"): ("Changed settings: storage", "settings"),
    ("POST", "/api/settings/storage/delete-old-runs"): ("Deleted old runs (Settings: storage)", ""),
    ("PUT", "/api/settings/pauses"): ("Changed settings: tasks", "settings"),
    ("PUT", "/api/settings/planned-tests"): ("Changed settings: planned tests", "settings"),
    ("PUT", "/api/settings/audit"): ("Changed settings: audit log", "settings"),
    ("POST", "/api/suites"): ("Created suite", "suite"),
    ("PUT", "/api/suites/{suite_id}"): ("Edited suite", "suite"),
    ("POST", "/api/suites/{suite_id}/clone"): ("Cloned suite", "suite"),
    ("DELETE", "/api/suites/{suite_id}"): ("Deleted suite", "suite"),
    ("POST", "/api/runs"): ("Started run", "run"),
    ("PUT", "/api/runs/{run_id}/saved"): ("Edited saved run", "run"),
    ("POST", "/api/runs/{run_id}/start"): ("Ran saved run now", "run"),
    ("POST", "/api/runs/{run_id}/run-again"): ("Ran again", "run"),
    ("PATCH", "/api/runs/{run_id}"): ("Edited run", "run"),
    ("POST", "/api/runs/{run_id}/cancel"): ("Cancelled run", "run"),
    ("POST", "/api/runs/{run_id}/continue"): ("Continued run", "run"),
    ("DELETE", "/api/runs/{run_id}"): ("Deleted run", "run"),
    ("DELETE", "/api/runs/{run_id}/test"): ("Deleted run set", "run"),
    ("POST", "/api/schedules"): ("Planned test", "planned test"),
    ("PATCH", "/api/schedules/{schedule_id}"): ("Turned planned test on or off", "planned test"),
    ("PUT", "/api/schedules/{schedule_id}"): ("Edited planned test", "planned test"),
    ("DELETE", "/api/schedules/{schedule_id}"): ("Deleted planned test", "planned test"),
}

# Changes nothing, machine traffic, or recorded where it happens (sign-in, sign-out).
SKIPPED = {
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("POST", "/api/settings/sso/test"),
    ("POST", "/api/endpoints/test"),
    ("POST", "/api/endpoints/{endpoint_id}/test"),
    ("POST", "/api/kubeconfigs/{kubeconfig_id}/test"),
    ("POST", "/api/suites/command-file"),
    ("POST", "/api/suites/command-preview"),
    ("POST", "/api/schedules/cron-preview"),
    # Pictures: an upload alone changes nothing; saving the prompt set that uses it is recorded.
    ("POST", "/api/pictures"),
    ("POST", "/api/pictures/info"),
}
SKIPPED_PREFIXES = ("/api/ai/", "/api/agent/")  # AI chats (its confirmed changes pass here as the user's), agents

ITEM_TABLES = {
    "user": (User, "username"),
    "group": (Group, "name"),
    "certificate": (CaCert, "name"),
    "kubeconfig": (Kubeconfig, "name"),
    "endpoint": (Endpoint, "name"),
    "agent": (Agent, "name"),
    "prompt set": (PromptSet, "name"),
    "system prompt": (SystemPrompt, "name"),
    "suite": (Suite, "name"),
    "run": (Run, "name"),
    "planned test": (Schedule, "name"),
}

SETTINGS_KEYS = {
    "/api/settings/suite-defaults": "suite_defaults",
    "/api/settings/storage": "storage",
    "/api/settings/pauses": "pauses",
    "/api/settings/planned-tests": "planned_tests",
    "/api/settings/audit": "audit",
}
AUDIT_SETTINGS_ROUTE = "/api/settings/audit"
# Changes that make a new item from an existing one: the line points to the new item.
NEW_ITEM_ROUTES = ("/clone", "/run-again")
# An edited saved run is replaced by new runs: the line compares the old set with the new one.
REPLACING_ROUTES = {"/api/runs/{run_id}/saved"}

# A field is secret when a part of its name is one of these (api_key, client_secret; not max_tokens).
SECRET_WORDS = {"secret", "password", "token", "key", "content"}  # content: a kubeconfig's text

# ---- recording


def record(
    username: str,
    action: str,
    kind: str = "",
    target_id: int | None = None,
    name: str = "",
    details: dict | None = None,
    address: str = "",
    category: str | None = None,
) -> None:
    """Write one line in its own database session, unless the audit log is off or its category (changes,
    sign_ins, failed_sign_ins, agent_sign_ups) is switched off in Settings -> Audit log. None = always (a
    change of those settings, so turning the log off leaves a trace).
    Never fails the caller: a line that cannot be written is logged as a warning instead."""
    try:
        with SessionLocal() as db:
            if category and not _recorded(settings_store.get_setting(db, "audit"), category):
                return
            db.add(
                AuditEvent(
                    username=(username or "")[:200],
                    action=action[:200],
                    target_kind=kind[:50],
                    target_id=target_id,
                    target_name=(name or "")[:300],
                    details=details or {},
                    address=(address or "")[:100],
                )
            )
            db.commit()
    except Exception:
        log.warning("Could not write the audit line %r", action, exc_info=True)


def _recorded(settings: dict, category: str) -> bool:
    """The audit log is on (off by default) and this event type is switched on."""
    return bool(settings.get("enabled")) and bool(settings.get(category, True))


# The change being handled now: who made it. current_user() fills it in (auth.py); the AI assistant's
# in-process calls run inside its request, so they keep its address.
_active: ContextVar[dict | None] = ContextVar("audit_active", default=None)


def signed_in_as(username: str) -> None:
    active = _active.get()
    if active is not None:
        active["user"] = username


def delete_older_than(days: int) -> int:
    """Remove lines older than `days` (Settings -> Audit log; 0 = keep forever)."""
    if days <= 0:
        return 0
    with SessionLocal() as db:
        deleted = db.execute(delete(AuditEvent).where(AuditEvent.at < now() - timedelta(days=days))).rowcount
        db.commit()
    return deleted or 0


# ---- what an item looks like, before and after a change

LONG_JSON = 20_000  # a longer value (e.g. a big prompt list) is not kept, only its size
HIDDEN = "(hidden)"
# Bookkeeping columns, not settings anyone changes.
NOT_SHOWN = {
    "id",
    "created_at",
    "updated_at",
    "created_by",
    "builtin",
    "give_up_minutes",
    "last_contact_at",
    "last_address",
    "versions",
    "key_hash",
    "signup_hash",
    "shared_key",
    "summary",
    "last_run_at",
    "last_run_ids",
    "last_error",
    "password_hash",
    "session_key",
    "last_login_at",
}


class Secret(str):
    """A secret's fingerprint, compared in memory only; written as "(hidden)"."""


def _is_secret(field: str) -> bool:
    return bool(SECRET_WORDS & set(re.split(r"[._\s-]", field.lower())))


def _plain(value: Any) -> Any:
    """JSON-safe: dates as text."""
    return json.loads(json.dumps(value, default=str))


def _fields(values: dict) -> dict:
    """The item as JSON, nested as it is; secrets (at any depth) become fingerprints."""
    fields = {}
    for name, value in values.items():
        if name in NOT_SHOWN:
            continue
        if _is_secret(name):
            fields[name] = Secret(hashlib.sha256(str(value).encode()).hexdigest()) if value else ""
        else:
            fields[name] = _field_value(value)
    return fields


def _field_value(value: Any) -> Any:
    if isinstance(value, dict):
        return _fields(value)
    if isinstance(value, list):
        return [_field_value(v) for v in value]
    return _plain(value)


def _run_set(db, run: Run) -> list[Run]:
    """The run's test: its set (same group_id), or just itself."""
    if not run.group_id:
        return [run]
    return list(db.scalars(select(Run).where(Run.group_id == run.group_id).order_by(Run.id)))


def _run_snapshot(db, run: Run) -> dict:
    """A run's test as the New run window set it up: the set's name, suite, agent and every run of it with
    its endpoint, label, kwargs and tasks, and the suite settings it copied (the prompt texts only counted)."""
    runs = _run_set(db, run)
    first = runs[0]
    config = {key: value for key, value in (first.config or {}).items() if key != "prompts"}
    config["prompt_count"] = len((first.config or {}).get("prompts") or [])
    return _fields(
        {
            "name": first.name,
            "notes": first.notes or "",
            "status": first.status,
            "run_ids": [r.id for r in runs],
            "suite": first.suite_name,
            "agent": first.agent_name,
            "model": first.model,
            "runs": [
                {
                    "endpoint": r.endpoint_name,
                    "label": r.variant,
                    "kwargs": r.entry_fields or {},
                    "continue_on_failure": r.continue_on_failure,
                    "give_up_after_minutes": r.give_up_minutes,
                    "pause_after": r.pause_after,
                    "pause_minutes": r.pause_minutes,
                    "pause_name": r.pause_name,
                    "tasks_before": r.tasks_before or [],
                    "tasks_after": r.tasks_after or [],
                }
                for r in runs
            ],
            "config": config,
        }
    )


def _snapshot(db, kind: str, item_id: int | None, path: str) -> dict:
    """The item's fields as they are now; {} when there is nothing to show."""
    if kind == "settings":
        if path in SETTINGS_KEYS:
            return _fields(dict(settings_store.get_setting(db, SETTINGS_KEYS[path])))
        row = db.get(AppSetting, sso.SETTINGS_KEY)
        return _fields(dict(row.value) if row else {})
    if kind not in ITEM_TABLES or item_id is None:
        return {}
    model, name_field = ITEM_TABLES[kind]
    item = db.get(model, item_id)
    if item is None:
        return {}
    if kind == "run":
        return _run_snapshot(db, item)
    values = {column.name: getattr(item, column.key) for column in model.__mapper__.columns}
    values["name"] = getattr(item, name_field)
    if kind == "user":
        values["groups"] = sorted(g.name for g in item.groups)
    elif kind == "group":
        values["members"] = sorted(u.username for u in item.members)
    return _fields(values)


def _shown(fields: dict, changed_secrets: set[str] = frozenset(), path: str = "") -> dict:
    """The item as written in the log: secrets hidden, a very long value only by its size."""
    shown = {}
    for name, value in fields.items():
        where = f"{path}{name}"
        shown[name] = _shown_value(value, where, changed_secrets)
    return shown


def _shown_value(value: Any, where: str, changed_secrets: set[str]) -> Any:
    if isinstance(value, Secret):
        return HIDDEN + (" (changed)" if where in changed_secrets else "")
    if isinstance(value, dict):
        return _shown(value, changed_secrets, where + ".")
    if isinstance(value, list):
        size = len(json.dumps(value))
        if size > LONG_JSON:
            return f"(not kept: {len(value):,} items, {size:,} characters)"
        return [_shown_value(v, where, changed_secrets) for v in value]
    size = len(json.dumps(value))
    return value if size <= LONG_JSON else f"(not kept: {size:,} characters)"


def _secrets_changed(before: dict, after: dict, path: str = "") -> set[str]:
    changed = set()
    for name, value in after.items():
        old = before.get(name)
        if isinstance(value, Secret) and value != old:
            changed.add(f"{path}{name}")
        elif isinstance(value, dict) and isinstance(old, dict):
            changed |= _secrets_changed(old, value, f"{path}{name}.")
    return changed


def _differences(before: dict, after: dict) -> dict:
    """The whole item before and after, and the names of the fields that changed; {} when none did."""
    changed = [field for field in sorted(set(before) | set(after)) if before.get(field) != after.get(field)]
    if not changed:
        return {}
    return {
        "changed": changed,
        "before": _shown(before),
        "after": _shown(after, _secrets_changed(before, after)),
    }


# ---- the middleware


def _find_route(scope, routes=None) -> tuple[str, dict] | None:
    """The route template and path parameters the router will pick for this request."""
    for route in scope["app"].router.routes if routes is None else routes:
        inner = getattr(route, "original_router", None)  # an included router (newer FastAPI)
        if inner is not None:
            found = _find_route(scope, inner.routes)
            if found:
                return found
            continue
        match, child = route.matches(scope)
        if match == Match.FULL:
            return getattr(route, "path", ""), child.get("path_params", {})
    return None


def _created_item(body: bytes) -> dict:
    """The new item from a create answer: {"id", "name"} or a list of them (runs)."""
    try:
        data = json.loads(body)
    except ValueError:
        return {}
    if isinstance(data, list):
        if not data or not isinstance(data[0], dict):
            return {}
        first = data[0]
        return {**first, "all_ids": [d.get("id") for d in data if isinstance(d, dict)]}
    if isinstance(data, dict) and isinstance(data.get("agent"), dict):
        return data["agent"]
    return data if isinstance(data, dict) else {}


class Change:
    """One changing request: what it will touch (looked up before), and the line it makes."""

    def __init__(self, method: str, template: str, params: dict, address: str):
        self.method, self.template = method, template
        self.action, self.kind = ROUTES.get((method, template), (f"{method} {template}", ""))
        self.item_id = next((int(v) for v in params.values() if str(v).isdigit()), None)
        self.address = address
        self.before: dict = {}
        self.name = ""
        # The new item's number comes from the answer: creates, and an edited saved run (new runs).
        self.reads_answer = method == "POST" or template in REPLACING_ROUTES

    def look_before(self) -> None:
        with SessionLocal() as db:
            self.before = _snapshot(db, self.kind, self.item_id, self.template)
        self.name = str(self.before.get("name") or "") if self.kind != "settings" else ""

    def line_after(self, user: str, answer: bytes) -> None:
        action, details = self.action, {}
        creates = self.method == "POST" and (self.item_id is None or self.template.endswith(NEW_ITEM_ROUTES))
        if creates and self.kind in ITEM_TABLES:
            action, details = self._created(answer)
        elif self.template in REPLACING_ROUTES:
            details = self._replaced(answer)
        elif self.method == "DELETE" and self.kind:
            details = {"before": _shown(self.before)} if self.before else {}
        elif self.method in ("PUT", "PATCH") or self.kind in ("settings", "run"):
            with SessionLocal() as db:
                after = _snapshot(db, self.kind, self.item_id, self.template)
            details = _differences(self.before, after)
            self.name = str(after.get("name") or self.name) if self.kind != "settings" else ""
        if self.template == "/api/settings/storage/delete-old-runs":
            details = _deleted_count(answer)
        kind = self.kind if self.kind != "settings" else ""
        always = self.template == AUDIT_SETTINGS_ROUTE  # switching recording off is itself recorded
        record(user, action, kind, self.item_id, self.name, details, self.address, None if always else "changes")

    def _replaced(self, answer: bytes) -> dict:
        """An edited saved run: the edit replaces its runs with new ones (new numbers). The line points
        to the new run and compares the old set with the new one."""
        created = _created_item(answer)
        self.item_id = created.get("id") if isinstance(created.get("id"), int) else self.item_id
        with SessionLocal() as db:
            after = _snapshot(db, self.kind, self.item_id, self.template)
        self.name = str(after.get("name") or self.name)
        return _differences(self.before, after)

    def _created(self, answer: bytes) -> tuple[str, dict]:
        """The new item (a clone's copy, the first run of a set) from the create answer."""
        created = _created_item(answer)
        self.item_id = created.get("id") if isinstance(created.get("id"), int) else None
        self.name = str(created.get("name") or created.get("username") or "")
        action = self.action
        if self.kind == "run" and created.get("status") == "saved":
            action = "Saved run for later"
        with SessionLocal() as db:
            after = _snapshot(db, self.kind, self.item_id, self.template)
        return action, {"after": _shown(after)} if after else {}


def _deleted_count(answer: bytes) -> dict:
    try:
        return {"runs": json.loads(answer).get("deleted", 0)}
    except (ValueError, AttributeError):
        return {}


class AuditTrail:
    """Plain ASGI middleware: records each successful change under /api (see ROUTES)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/api/ai/"):
            await self._as_ai_request(scope, receive, send)
            return
        change = self._change_for(scope)
        if change is None:
            await self.app(scope, receive, send)
            return
        await run_in_threadpool(change.look_before)
        active = {"user": "", "address": change.address}
        token = _active.set(active)
        status, chunks = 0, []

        async def remember(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                if change.reads_answer:
                    chunks.append(message.get("body", b""))
                # Written before the answer's last part (WAL: the request's own reads do not block it),
                # so a caller that reads the log right after its change finds the line.
                if not message.get("more_body") and 200 <= status < 300:
                    await run_in_threadpool(change.line_after, active["user"], b"".join(chunks))
            await send(message)

        try:
            await self.app(scope, receive, remember)
        finally:
            _active.reset(token)

    async def _as_ai_request(self, scope, receive, send):
        """The assistant's confirmed changes are API calls made inside this request: they are
        recorded as the user's, from the user's address."""
        token = _active.set({"user": "", "address": _client_address(scope)})
        try:
            await self.app(scope, receive, send)
        finally:
            _active.reset(token)

    @staticmethod
    def _change_for(scope) -> Change | None:
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH", "DELETE"):
            return None
        if not scope["path"].startswith("/api/") or scope["path"].startswith(SKIPPED_PREFIXES):
            return None
        found = _find_route(scope)
        if found is None or (scope["method"], found[0]) in SKIPPED:
            return None
        outer = _active.get()  # an AI assistant call inside the user's own request
        address = outer["address"] if outer else _client_address(scope)
        return Change(scope["method"], found[0], found[1], address)


def _client_address(scope) -> str:
    client = scope.get("client")
    return client[0] if client else ""
