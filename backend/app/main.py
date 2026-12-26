"""App entry point: API + the built web UI from one container."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import agent_api, ai, config, engines, vllm_metrics
from .agent_api import MAX_BODY_BYTES
from .api import router
from .audit import AuditTrail
from .auth import ReaderUser, create_initial_admin
from .builtin_prompts import seed_builtin_sets, seed_builtin_suites, seed_builtin_system_prompts
from .db import SessionLocal, Suite, now, upgrade_schema
from .dispatch import dispatcher
from .scheduling import fill_schedule_crons, scheduler_loop

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

EXAMPLE_SUITE = {
    "name": "Quick check",
    "description": "Small example: 4 concurrency levels, 20 requests each, repeated 3 times.",
    "config": {
        "engine": "guidellm",
        "guidellm": {"warmup_fraction": 0.0, "cooldown_fraction": 0.0, "http2": True},
        "aiperf": {
            "request_rate": 0.0,
            "arrival_pattern": "constant",
            "workers_max": 8,
            "use_server_token_count": True,
            "tokenizer": "",
        },
        "api_mode": "chat",
        "system_prompt": "",
        "prompts": [
            "Explain what a load balancer does in three sentences.",
            "Write a short poem about the sea.",
            "List five tips for writing readable code.",
            "Summarize the causes of the French Revolution in one paragraph.",
        ],
        "max_tokens": 128,
        "temperature": 0.0,
        "concurrency_levels": [1, 2, 4, 8],
        "load_mode": "requests",
        "requests_per_level": 20,
        "duration_seconds": 30,
        "repetitions": 3,
        "warmup_requests": 2,
        "request_timeout_s": 120,
        "vllm": {"enabled": False, "interval_s": 1.0, "metrics": vllm_metrics.DEFAULT_METRICS},
        "cooldown_s": 1.0,
        "extra_body": {},
    },
}


def upgrade_suites() -> None:
    """Bring suites saved by older versions up to date:
      - the built-in engine was removed in 0.1.3: such suites switch to AIPerf
      - the server-metrics choice (config.vllm) replaced scrape_interval_s
    Past runs are not changed; they keep the settings they ran with."""
    with SessionLocal() as db:
        for suite in db.scalars(select(Suite)):
            cfg = dict(suite.config)
            if cfg.get("engine") not in ("guidellm", "aiperf"):
                cfg["engine"] = "aiperf"
            if "vllm" not in cfg:
                cfg["vllm"] = {
                    "enabled": True,
                    "interval_s": cfg.get("scrape_interval_s", 1.0),
                    "metrics": vllm_metrics.DEFAULT_METRICS,
                }
            cfg.pop("scrape_interval_s", None)
            if cfg != suite.config:
                suite.config = cfg
        db.commit()


def tick_new_default_metrics() -> None:
    """Settings -> Suite defaults keeps the metric list it was saved with, so a metric that became a
    default later (the prefix-cache lookups and hits, 2026-11-22) stayed off for new suites. At
    start-up, every default metric this saved list has not seen yet is ticked in it once.
    The app_settings row "seen_default_metrics" remembers which defaults
    were handled, so a metric an admin unticks afterwards stays off."""
    from .db import AppSetting

    prefix = {"vllm:prefix_cache_queries", "vllm:prefix_cache_hits"}
    with SessionLocal() as db:
        saved = db.get(AppSetting, "suite_defaults")
        seen_row = db.get(AppSetting, "seen_default_metrics")
        # Before this existed: every default except the two prefix metrics had been seen.
        seen = set(seen_row.value["metrics"]) if seen_row else set(vllm_metrics.DEFAULT_METRICS) - prefix
        new = [m for m in vllm_metrics.DEFAULT_METRICS if m not in seen]
        if saved and new and "vllm" in saved.value:
            vllm = dict(saved.value["vllm"])
            vllm["metrics"] = sorted(set(vllm.get("metrics") or []) | set(new))
            saved.value = {**saved.value, "vllm": vllm}
        record = {"metrics": list(vllm_metrics.DEFAULT_METRICS)}
        if seen_row:
            seen_row.value = record
        else:
            db.add(AppSetting(key="seen_default_metrics", value=record))
        db.commit()


def share_server_metrics_defaults() -> None:
    """Suite defaults had their own server metrics for KV cache filling until 2026-12-06; now one setting
    is for both. Once, at start-up: on in either section stays on, and the KV cache one is removed."""
    from .db import AppSetting

    with SessionLocal() as db:
        saved = db.get(AppSetting, "suite_defaults")
        kv_cache = (saved.value.get("kv_cache") or {}) if saved else {}
        if "vllm" not in kv_cache:
            return
        own = dict(kv_cache.pop("vllm") or {})
        shared = dict(saved.value.get("vllm") or own)
        shared["enabled"] = bool(shared.get("enabled") or own.get("enabled"))
        shared["metrics"] = shared.get("metrics") or own.get("metrics") or []
        saved.value = {**saved.value, "vllm": shared, "kv_cache": kv_cache}
        db.commit()


def move_prompts_to_sets() -> int:
    """Older versions saved single prompts; now suites use prompt sets. Once, at start-up:
      1. each saved prompt becomes a set with that one prompt (same name, text and author);
      2. suites that ticked prompts now tick those sets, in the same order;
      3. the old rows are removed, so this does nothing on the next start.
    Built-in single prompts of an unreleased test build (column "locked" set) map to the built-in
    set of the same benchmark. Returns how many prompts were moved."""
    from sqlalchemy import inspect, text

    from .db import PromptSet, engine

    columns = {c["name"] for c in inspect(engine).get_columns("prompts")}
    with SessionLocal() as db:
        extra = ", locked, source" if {"locked", "source"} <= columns else ""
        rows = db.execute(
            text(f"SELECT id, name, text, description, created_by, created_at{extra} FROM prompts ORDER BY id")
        ).all()
        if not rows:
            return 0
        sets_by_name = {s.name: s for s in db.scalars(select(PromptSet))}
        new_id = {}
        for row in rows:
            if extra and row.locked:
                if row.source in sets_by_name:
                    new_id[row.id] = sets_by_name[row.source].id
                continue
            prompt_set = sets_by_name.get(row.name)
            if prompt_set is None or prompt_set.locked:
                name = row.name if prompt_set is None else f"{row.name} (saved prompt)"
                # Plain SQL gives SQLite dates back as text ("2026-11-21 10:00:00.123"): turn them into datetimes.
                created = row.created_at
                if isinstance(created, str):
                    created = datetime.fromisoformat(created)
                prompt_set = PromptSet(
                    name=name[:120],
                    description=row.description or "",
                    prompts=[row.text],
                    created_by=row.created_by or "",
                    created_at=created or now(),
                )
                db.add(prompt_set)
                db.flush()
                sets_by_name[prompt_set.name] = prompt_set
            new_id[row.id] = prompt_set.id
        for suite in db.scalars(select(Suite)):
            cfg = dict(suite.config)
            if cfg.get("prompt_ids") and not cfg.get("prompt_set_ids"):
                ids = [new_id[i] for i in cfg["prompt_ids"] if i in new_id]
                cfg["prompt_set_ids"] = list(dict.fromkeys(ids))  # keep order, drop repeats
                cfg.pop("prompt_ids")
                suite.config = cfg
        db.execute(text("DELETE FROM prompts"))
        db.commit()
    logging.getLogger("tokenridge").info("moved %s saved prompt(s) into prompt sets", len(rows))
    return len(rows)


def encrypt_plain_secrets() -> int:
    """Secrets saved by older versions are plain text: encrypt them once. Returns how many."""
    from sqlalchemy import text

    from . import secret_box
    from .db import AppSetting

    count = 0
    with SessionLocal() as db:
        rows = db.execute(
            text("SELECT id, api_key FROM endpoints WHERE api_key <> '' AND api_key NOT LIKE 'enc:v1:%'")
        ).all()
        for endpoint_id, plain in rows:
            db.execute(
                text("UPDATE endpoints SET api_key = :v WHERE id = :id"),
                {"v": secret_box.encrypt(plain), "id": endpoint_id},
            )
            count += 1
        sso_row = db.get(AppSetting, "sso")
        if (
            sso_row
            and sso_row.value.get("client_secret")
            and not secret_box.is_encrypted(sso_row.value["client_secret"])
        ):
            sso_row.value = {**sso_row.value, "client_secret": secret_box.encrypt(sso_row.value["client_secret"])}
            count += 1
        db.commit()
    if count:
        logging.getLogger("tokenridge").info("encrypted %s stored secret(s) from an older version", count)
    return count


def report_unreadable_secrets() -> list[str]:
    """Log once at start-up which stored secrets cannot be decrypted with the current
    ENCRYPTION_KEY, naming each endpoint (never the value). Returns the names, for tests."""
    from sqlalchemy import text

    from . import secret_box
    from .db import AppSetting

    names = []
    with SessionLocal() as db:
        for name, stored in db.execute(text("SELECT name, api_key FROM endpoints WHERE api_key LIKE 'enc:v1:%'")):
            if not secret_box.can_decrypt(stored):
                names.append(f"The API key of endpoint '{name}'")
        sso_row = db.get(AppSetting, "sso")
        stored = (sso_row.value if sso_row else {}).get("client_secret")
        if secret_box.is_encrypted(stored) and not secret_box.can_decrypt(stored):
            names.append("The SSO client secret")
    for name in names:
        logging.getLogger("tokenridge.secrets").error(
            "%s cannot be decrypted: was ENCRYPTION_KEY changed? Enter it again in the app.", name
        )
    return names


def prepare_database() -> None:
    """Upgrades and built-in items, before the app answers: in a worker thread, like all database work."""
    upgrade_schema()
    engines.remove_leftover_prompt_files()  # tagged or shuffled prompt copies never stay on disk
    encrypt_plain_secrets()
    report_unreadable_secrets()  # names each endpoint whose stored key the current key cannot open
    if not config.ENCRYPTION_KEY_FROM_ENV:
        logging.getLogger("tokenridge").warning(
            "ENCRYPTION_KEY is not set: stored secrets are encrypted with a key kept in the data volume. "
            "Copy it from %s/encryption.key into .env as ENCRYPTION_KEY.",
            config.DATA_DIR,
        )
    create_initial_admin()  # only on the very first start; then the database decides
    seed_builtin_sets()  # MT-Bench and HumanEval prompt sets (locked, can be cloned)
    seed_builtin_system_prompts()  # "Helpful assistant" (locked, can be cloned)
    move_prompts_to_sets()  # single saved prompts of older versions become 1-prompt sets
    fill_schedule_crons()  # repeating planned tests of older versions get their cron
    seed_builtin_suites()  # easy MT-Bench and HumanEval suites (locked, can be cloned)
    upgrade_suites()
    tick_new_default_metrics()  # metrics that became defaults later are ticked once in Suite defaults
    share_server_metrics_defaults()  # one server metrics setting for both load types (2026-12-06)
    with SessionLocal() as db:
        if not db.scalar(select(Suite.id).limit(1)):
            db.add(Suite(**EXAMPLE_SUITE))
            db.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(prepare_database)
    await dispatcher.start()
    scheduler = asyncio.create_task(scheduler_loop())  # starts planned tests when their time comes
    yield
    scheduler.cancel()


# ---- browser security headers

# The UI loads only its own files. Inline styles are allowed because React and the charts set
# style attributes; scripts only from the app itself.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
    "frame-ancestors 'none'"
)
# The API docs page loads its viewer from a CDN, so it gets the other headers but not the CSP.
NO_CSP_PATHS = ("/api/docs", "/docs/oauth2-redirect", "/redoc")


# Without a session cookie or an Authorization header a request is a sign-in or an agent sign-up: a few
# hundred bytes. The small limit stops anyone on the network from filling the memory without signing in.
UNSIGNED_BODY_BYTES = 64 * 1024


def body_limit(headers: list[tuple[bytes, bytes]]) -> int:
    """MAX_BODY_BYTES for a request that claims a sign-in, UNSIGNED_BODY_BYTES for the rest. Only a claim:
    the route still checks the sign-in."""
    for name, value in headers:
        if name == b"authorization" or (name == b"cookie" and b"tokenridge_session=" in value):
            return MAX_BODY_BYTES
    return UNSIGNED_BODY_BYTES


class BodyLimit:
    """Refuses request bodies over body_limit(), counted as they arrive (a Content-Length can be
    missing or wrong). Plain ASGI, like SecurityHeaders."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = scope.get("headers") or []
        limit = body_limit(headers)
        length = dict(headers).get(b"content-length", b"0")
        if not length.isdigit() or int(length) > limit:
            response = JSONResponse({"detail": "The request is too large"}, status_code=413)
            await response(scope, receive, send)
            return
        received = 0

        async def counting_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise StarletteHTTPException(413, "The request is too large")
            return message

        await self.app(scope, counting_receive, send)


CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
REFUSED_FETCH_SITES = {b"cross-site", b"same-site"}


def own_hosts(headers: dict) -> set[str]:
    """Host names (with port) this app is reached by: the Host header, a proxy's X-Forwarded-Host
    and PUBLIC_URL."""
    hosts = {headers.get(b"host", b"").decode("latin-1").lower()}
    hosts |= {h.strip().lower() for h in headers.get(b"x-forwarded-host", b"").decode("latin-1").split(",")}
    public_url = os.getenv("PUBLIC_URL", "").strip()
    if public_url:
        hosts.add(urlsplit(public_url).netloc.lower())
    return hosts - {""}


def from_another_site(headers: dict) -> bool:
    """A browser request made by another website's page (a forged change). Browsers say so in
    Sec-Fetch-Site; older ones are checked by Origin. Scripts, curl and agents send neither."""
    fetch_site = headers.get(b"sec-fetch-site")
    if fetch_site is not None:
        return fetch_site in REFUSED_FETCH_SITES
    origin = headers.get(b"origin")
    if not origin:
        return False
    return urlsplit(origin.decode("latin-1")).netloc.lower() not in own_hosts(headers)


class SameSiteChanges:
    """Refuses API changes (POST, PUT, PATCH, DELETE) sent by another website's page: the sign-in
    cookie would go with them. Plain ASGI, like SecurityHeaders."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        is_api_change = (
            scope["type"] == "http" and scope["method"] in CHANGING_METHODS and scope["path"].startswith("/api/")
        )
        if is_api_change and from_another_site(dict(scope.get("headers") or [])):
            response = JSONResponse({"detail": "Changes from another website are refused"}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


# The app uses none of these browser features: a page or script injected into it cannot either.
PERMISSIONS_POLICY = b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"


class SecurityHeaders:
    """Adds the browser security headers to every response. Plain ASGI (not BaseHTTPMiddleware), so
    the streamed AI answers pass through unchanged."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        extra = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"same-origin"),
            (b"permissions-policy", PERMISSIONS_POLICY),
        ]
        if not scope["path"].startswith(NO_CSP_PATHS):
            extra.append((b"content-security-policy", CONTENT_SECURITY_POLICY.encode()))
        if config.COOKIE_SECURE:  # only when the app is served over HTTPS
            extra.append((b"strict-transport-security", b"max-age=31536000"))

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + extra
            await send(message)

        await self.app(scope, receive, send_with_headers)


app = FastAPI(
    title="TokenRidge",
    version=config.APP_VERSION,
    lifespan=lifespan,
    # The API description is served below, only to signed-in users (it lists every route).
    docs_url=None,
    openapi_url=None,
)
# Innermost: sees the signed-in user and the answer before it is compressed.
app.add_middleware(AuditTrail)
app.add_middleware(BodyLimit)
app.add_middleware(SameSiteChanges)
app.add_middleware(SecurityHeaders)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SECRET_KEY,
    session_cookie="tokenridge_session",
    max_age=config.SESSION_HOURS * 3600,
    same_site="lax",
    https_only=config.COOKIE_SECURE,
)
# Responses over 1 KB are sent compressed when the browser asks for it (the app code from about
# 1.4 MB to 0.4 MB). Starlette never compresses event streams, so the AI assistant still streams.
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.include_router(router)
app.include_router(ai.router)
app.include_router(agent_api.router)


@app.get("/api/openapi.json", include_in_schema=False)
def openapi_description(_: ReaderUser):
    return app.openapi()


@app.get("/api/docs", include_in_schema=False)
def api_docs(_: ReaderUser):
    return get_swagger_ui_html(openapi_url="/api/openapi.json", title="TokenRidge API")


@app.get("/api/health")
def health():
    # Docker's health check: healthy only while the database answers. The answer never names the
    # database (signed-in users see its type on the About page).
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logging.getLogger("tokenridge").error("health check: the database does not answer: %s", exc)
        return JSONResponse({"ok": False}, status_code=503)
    return {"ok": True}


class LongCacheStaticFiles(StaticFiles):
    """The built app files: their names carry the build's hash, so a new version has new names and the
    browser may keep these for a year. index.html (which names them) is always checked again."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


if STATIC_DIR.exists():
    app.mount("/assets", LongCacheStaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        """Serve the single-page UI for every non-API path."""
        if path.startswith("api/"):
            raise HTTPException(404, "Not found")
        file = STATIC_DIR / path
        if path and file.is_file() and STATIC_DIR in file.resolve().parents:
            return FileResponse(file)
        # "no-cache": the browser must ask for the page again each time, so it picks up a new
        # version right after an update (the script files have unique names, so they can be cached).
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
