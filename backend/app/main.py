"""App entry point: API + the built web UI from one container."""

import asyncio
import logging
from datetime import datetime
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from starlette.middleware.sessions import SessionMiddleware

from . import config, engines, vllm_metrics
from .api import router
from . import ai
from .auth import create_initial_admin
from .builtin_prompts import seed_builtin_sets, seed_builtin_suites
from .scheduling import fill_schedule_crons
from .db import SessionLocal, Suite, cap_names, now, upgrade_schema
from .runner import manager
from .scheduling import scheduler_loop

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
            "workers_max": 0,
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
      - the built-in engine was removed in 0.3: such suites switch to AIPerf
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


@asynccontextmanager
async def lifespan(_: FastAPI):
    upgrade_schema()
    cap_names()  # names longer than NAME_MAX from older versions are cut once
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
    move_prompts_to_sets()  # single saved prompts of older versions become 1-prompt sets
    fill_schedule_crons()  # repeating planned tests of older versions get their cron
    seed_builtin_suites()  # easy MT-Bench and HumanEval suites (locked, can be cloned)
    upgrade_suites()
    tick_new_default_metrics()  # metrics that became defaults later are ticked once in Suite defaults
    with SessionLocal() as db:
        if not db.scalar(select(Suite.id).limit(1)):
            db.add(Suite(**EXAMPLE_SUITE))
            db.commit()
    await manager.start()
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


class SecurityHeaders:
    """Adds the browser security headers to every response. Plain ASGI (not BaseHTTPMiddleware), so
    the streamed AI answers pass through unchanged."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        extra = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"same-origin"),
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
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)
app.add_middleware(SecurityHeaders)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SECRET_KEY,
    session_cookie="tokenridge_session",
    max_age=config.SESSION_HOURS * 3600,
    same_site="lax",
    https_only=config.COOKIE_SECURE,
)
app.include_router(router)
app.include_router(ai.router)


@app.get("/api/health")
def health():
    return {"ok": True, "database": "sqlite" if config.DATABASE_URL.startswith("sqlite") else "postgresql"}


if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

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
