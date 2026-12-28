"""The AI assistant's tools.

Every tool works through the app's own API (`AppClient`): an in-process HTTP call to `/api/...`
with the signed-in user's own cookie, so the role checks and validation are the same as when the
user clicks. The assistant can therefore never do more than the user.

Three kinds of tools:
  read     run at once (list, get, compare, help, test an endpoint); the result goes back to the model.
  propose  never run by the model: they build a proposal card (what would be sent where); the turn
           stops, and only the user's Confirm sends it (ai.confirm_proposal).
  ui       talk to the page: ask_user (a question with options), open_page, start_new_chat,
           update_todo_list (the plan of a longer request as a checklist).

The tool list is MCP-shaped (name, description, JSON schema), so an MCP server can reuse it.
"""

import difflib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import ValidationError

from .ai_help import HELP_TOPICS
from .dispatch import server_key

# Longest tool result sent to the model, in characters (about 3-4 characters per token).
RESULT_MAX = 12_000
# Paths the assistant may never call, also not through a confirmed proposal.
BLOCKED_PATHS = re.compile(r"^/(auth|ai)(/|$)|^/users/\d+/password$|^/settings/sso(/|$)")
# Path text that httpx or the router would change before the route is found ("/runs/5/../../users",
# "/%75sers"): refused, so the path that is checked is the path that is called.
UNSAFE_PATH = re.compile(r"%|\\|//|#|[\x00-\x1f\x7f]|(^|/)\.{1,2}(/|$)")
# Pages open_page may open.
PAGES = re.compile(r"^/(runs(/\d+)?|compare\?ids=[\d,]+|planned|suites|endpoints|settings|access|about)$")

# Request metrics shown per level unless all_metrics is asked for. Kept short: with more, a run with
# 11 levels or 4 compared runs did not fit in RESULT_MAX and the model guessed the rest.
KEY_METRICS = [
    "requests",
    "ok",
    "errors",
    "error_rate",
    "requests_per_s",
    "output_tokens_per_s",
    "ttft_ms_p50",
    "ttft_ms_p95",
    "itl_ms_p50",
    "latency_ms_p50",
    "latency_ms_p95",
]
# compare_runs shows fewer per run (up to 8 runs side by side).
COMPARE_METRICS = ["error_rate", "output_tokens_per_s", "ttft_ms_p50", "ttft_ms_p95", "latency_ms_p95"]
# Text that looks like an API key or token (it must never be written into a name or notes).
KEY_LIKE = re.compile(r"\bsk-[\w-]{4,}|api[ _-]?key|\bkey\s*[:=]|\btoken\s*[:=]|bearer\s", re.IGNORECASE)


class ToolError(Exception):
    """A tool could not do its job; the message goes back to the model so it can try otherwise."""


class AppClient:
    """Calls the app's own API in-process, as the signed-in user (their cookie or Basic header)."""

    def __init__(self, app, headers: dict[str, str]):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://tokenridge.internal/api",
            headers=headers,
            timeout=60,
        )

    async def call(self, method: str, path: str, body: Any = None, params: dict | None = None) -> httpx.Response:
        return await self.client.request(method, path, json=body, params=params)

    async def get(self, path: str, params: dict | None = None) -> Any:
        """GET a JSON value; an error becomes a ToolError with the API's own message."""
        response = await self.call("GET", path, params=params)
        if response.status_code >= 400:
            raise ToolError(
                f"HTTP {response.status_code}: {error_text(response)}. Next: check the ids with a list tool and try once more; "
                "if it fails again, tell the user what failed."
            )
        return response.json()

    async def close(self):
        await self.client.aclose()


def error_text(response: httpx.Response) -> str:
    """The API's error message (FastAPI puts it in "detail")."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return response.text[:300]
    if isinstance(detail, list):  # validation errors
        return "; ".join(f"{'.'.join(str(p) for p in d.get('loc', [])[1:])}: {d.get('msg')}" for d in detail)[:600]
    return str(detail)[:600]


# ------------------------------------------------------------------ making results small


def rounded(value: Any) -> Any:
    """Numbers with 4 significant digits, so results stay short. Text in token, key, password and
    secret fields is hidden: results go into the chat and to the AI endpoint (a new agent's
    sign-up token, for example)."""
    if isinstance(value, float):
        return float(f"{value:.4g}")
    if isinstance(value, dict):
        return {k: "(hidden)" if is_secret(k, v) else rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [rounded(v) for v in value]
    return value


SECRET_FIELD = re.compile(r"(token|password|secret|api_key|_key)$", re.IGNORECASE)


def is_secret(name: Any, value: Any) -> bool:
    return isinstance(value, str) and bool(value) and bool(SECRET_FIELD.search(str(name)))


def short(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + f"… ({len(text):,} characters)"


def as_result(value: Any) -> str:
    """JSON for the model, cut to RESULT_MAX with a note."""
    text = json.dumps(rounded(value), ensure_ascii=False, separators=(",", ":"))
    if len(text) > RESULT_MAX:
        text = text[:RESULT_MAX] + "… (cut: ask for less, for example with a filter or one item)"
    return text


def mean_sd(stat: Any) -> Any:
    """{"mean": 78.5, "std": 20.7, "n": 2} -> "78.56 (sd 20.7)"; plain numbers stay."""
    if isinstance(stat, dict) and "mean" in stat:
        mean, sd = stat.get("mean"), stat.get("std") or 0
        return f"{mean:.4g} (sd {sd:.3g})" if sd else float(f"{mean:.4g}")
    return stat


def unstable_metrics(metrics: dict, names: list[str] = KEY_METRICS) -> list[str]:
    """Key metrics whose standard deviation between repetitions is above 10% of the mean (a small model
    does not judge this reliably from the numbers)."""
    out = []
    for key in names:
        stat = metrics.get(key)
        if isinstance(stat, dict) and stat.get("mean") and (stat.get("std") or 0) > 0.1 * abs(stat["mean"]):
            out.append(key)
    return out


def level_key(load_type: str | None) -> str:
    """What a level is, as the key name: a plain "level" was read as requests per second."""
    return "unique_prompts_in_cache" if load_type == "kv_cache" else "concurrent_requests"


def level_brief(level: dict, all_metrics: bool, load_type: str | None = None, names: list[str] = KEY_METRICS) -> dict:
    metrics = level.get("metrics") or {}
    keys = sorted(metrics) if all_metrics else [k for k in names if k in metrics]
    out = {level_key(load_type): level.get("concurrency"), "repetitions": level.get("repetitions")}
    out.update({k: mean_sd(metrics[k]) for k in keys})
    # Counts are per repetition (one stage); say so and give the total, so the model does not mix them up.
    for key in ("requests", "ok", "errors"):
        if key in out:
            out[f"{key}_per_repetition"] = out.pop(key)
    if (level.get("repetitions") or 0) >= 2:
        noisy = unstable_metrics(metrics, names)
        out["varies_a_lot_between_repetitions"] = noisy or "no: every key metric within 10% of its mean"
    requests = (metrics.get("requests") or {}).get("mean")
    if requests is not None and level.get("repetitions"):
        out["requests_all_repetitions"] = rounded(requests * level["repetitions"])
    server = level.get("server") or {}
    if server:
        out["server"] = {k: mean_sd(v) for k, v in list(server.items())[: (200 if all_metrics else 25)]}
    for part in ("cold", "warm"):  # KV cache filling: repetition 1 (cold) vs the others (warm)
        stat = ((level.get(part) or {}).get("metrics") or {}).get("ttft_ms_p95")
        if stat:
            out[f"ttft_ms_p95_{part}"] = mean_sd(stat)
    return out


def cache_effect(levels: list[dict]) -> str | None:
    """KV cache filling: up to how many unique prompts repeats started clearly faster than the first time
    (warm TTFT p95 at least 20% below cold). A small model did not find this in the per-level numbers."""
    helped, counts = [], []
    for level in levels:
        cold = (((level.get("cold") or {}).get("metrics") or {}).get("ttft_ms_p95") or {}).get("mean")
        warm = (((level.get("warm") or {}).get("metrics") or {}).get("ttft_ms_p95") or {}).get("mean")
        if cold and warm:
            counts.append(level["concurrency"])
            if warm < 0.8 * cold:
                helped.append(level["concurrency"])
    if not counts:
        return None
    if not helped:
        return "Repeats were never clearly faster than the first time: no prefix-cache benefit was measured."
    last = max(helped)
    later = [n for n in counts if n > last]
    text = (
        f"The prefix cache helped up to {last} unique prompts (repeats' TTFT p95 at least 20% lower than the "
        "first time)"
    )
    if later:
        return (
            text
            + f"; from {later[0]} on, repeats were as slow as the first time, so the cache holds about {last} of these prompts."
        )
    return text + "."


def config_brief(config: dict) -> dict:
    """A suite or run config without the long prompt texts."""
    config = dict(config or {})
    prompts = config.pop("prompts", None) or []
    for key in ("prompt_ids", "system_prompt_text_id", "revision_ids"):  # ids mean nothing to the assistant
        config.pop(key, None)
    count = config.pop("prompt_count", len(prompts))  # suites of prompt sets and runs come with the count
    config["prompts"] = {"count": count, "examples": [short(p, 200) for p in prompts[:3]]}
    if count == len(prompts):  # all texts are here (a suite's own prompts)
        config["prompts"]["characters_all_prompts_together"] = sum(len(p) for p in prompts)
    config["system_prompt"] = short(config.get("system_prompt", ""), 300)
    vllm = config.get("vllm") or {}
    if vllm.get("metrics"):
        config["vllm"] = {**vllm, "metrics": f"{len(vllm['metrics'])} metrics"}
    # Only the options of the engine in use.
    other = "aiperf" if config.get("engine") == "guidellm" else "guidellm"
    config.pop(other, None)
    # Only the fields of the load type in use.
    if config.get("load_type") == "kv_cache":
        for key in ("concurrency_levels", "load_mode", "requests_per_level", "requests_factor", "requests_min"):
            config.pop(key, None)
    else:
        config.pop("cache_counts", None)
        config.pop("cache_concurrency", None)
        # Only the request-count fields of the load mode in use (the others are kept but not used).
        mode = config.get("load_mode") or "prompts"
        if mode != "requests":
            for key in ("requests_per_level", "requests_factor", "requests_min"):
                config.pop(key, None)
        if mode != "duration":
            config.pop("duration_seconds", None)
            config.pop("duration_end", None)
        config["load_mode"] = f"{mode} ({LOAD_MODE_TEXT.get(mode, '')} per level and repetition)"
    return config


LOAD_MODE_TEXT = {
    "prompts": "each prompt once",
    "per_stream": "each prompt once per concurrent request",
    "requests": "a fixed number of requests",
    "duration": "a fixed time",
}


def suite_key_lines(config: dict) -> list[str]:
    """The few suite settings a user wants to see before starting it (engine, load, prompts, repetitions)."""
    engine = "NVIDIA AIPerf" if config.get("engine") == "aiperf" else "GuideLLM"
    if config.get("load_type") == "kv_cache":
        counts = ", ".join(str(n) for n in config.get("cache_counts") or [])
        load = f"KV cache filling with {counts} unique prompts, {config.get('cache_concurrency', 1)} at a time"
    else:
        levels = ", ".join(str(n) for n in config.get("concurrency_levels") or [])
        mode = LOAD_MODE_TEXT.get(config.get("load_mode") or "prompts", "")
        load = f"concurrency {levels} ({mode} per level)"
    prompts = config.get("prompt_count") or len(config.get("prompts") or [])
    prompt_text = f"{prompts} prompt" + ("s" if prompts != 1 else "") if prompts else "saved prompt sets"
    metrics = "on" if (config.get("vllm") or {}).get("enabled") else "off"
    return [
        f"Engine: {engine} · Load: {load}",
        f"Prompts: {prompt_text}, up to {config.get('max_tokens')} output tokens"
        f" · {config.get('repetitions')} repetitions · server metrics {metrics}",
    ]


def run_brief(run: dict) -> dict:
    """A run of a list, with its headline numbers."""
    keys = ["id", "name", "variant", "status", "suite_id", "suite_name", "endpoint_id", "endpoint_name", "model"]
    out = {k: run.get(k) for k in keys if run.get(k) not in (None, "")}
    out.update({"engine": run.get("engine_label"), "load_type": run.get("load_type"), "created": run.get("created_at")})
    if run.get("group_id"):
        out["set"] = run["group_id"]
    if run.get("headline"):
        out["best_level"] = run["headline"]
    if run.get("error"):
        out["error"] = short(run["error"], 200)
    return out


# ------------------------------------------------------------------ read tools


async def list_runs(app: AppClient, args: dict) -> Any:
    runs = await app.get("/runs")
    text = (args.get("search") or "").lower()
    for key in ("status", "suite_id", "endpoint_id"):
        if args.get(key) not in (None, ""):
            runs = [r for r in runs if r.get(key) == args[key]]
    if text:
        runs = [r for r in runs if text in f"{r['name']} {r.get('variant', '')} {r.get('model', '')}".lower()]
    if args.get("oldest_first"):
        runs = sorted(runs, key=lambda r: r.get("created_at") or "")
    limit = max(1, min(int(args.get("limit") or 20), 100))
    out = {"total": len(runs), "shown": min(limit, len(runs)), "runs": [run_brief(r) for r in runs[:limit]]}
    if len(runs) > limit:
        hidden = "newer" if args.get("oldest_first") else "older"
        out["note"] = f"{len(runs) - limit} {hidden} runs are not shown; raise limit to see them."
    return out


async def get_run(app: AppClient, args: dict) -> Any:
    run = await app.get(f"/runs/{int(args['run_id'])}")
    all_metrics = bool(args.get("all_metrics"))
    summary = run.get("summary") or {}
    out = run_brief(run)
    out.update(
        {
            "notes": run.get("notes"),
            "endpoint_url": run.get("endpoint_url"),
            "started": run.get("started_at"),
            "finished": run.get("finished_at"),
            "live": run.get("live"),
            "config": config_brief(run.get("config") or {}),
            "levels": [
                level_brief(level, all_metrics, run.get("load_type")) for level in summary.get("by_concurrency") or []
            ],
            "top_errors": summary.get("top_errors") or [],
            "engine_version": summary.get("engine_version"),
        }
    )
    if len(run.get("group") or []) > 1:
        out["other_runs_of_set"] = [{"id": r["id"], "label": r["variant"], "status": r["status"]} for r in run["group"]]
    if args.get("include_stages"):
        out["stages"] = [
            {
                "repetition": s["repetition"],
                level_key(run.get("load_type")): s["concurrency"],
                **{k: v for k, v in (s.get("metrics") or {}).items() if all_metrics or k in KEY_METRICS},
            }
            for s in run.get("stages") or []
        ]
    effect = cache_effect(summary.get("by_concurrency") or [])
    return {"cache_effect": effect, **out} if effect else out  # the conclusion first, before the numbers


# Metrics judged per level by compare_runs: name -> True when higher is better.
JUDGED = {"output_tokens_per_s": True, "ttft_ms_p95": False, "latency_ms_p95": False, "error_rate": False}


def best_per_level(runs: list[dict]) -> list[dict]:
    """For each level and key metric: the best run, and whether its lead is bigger than the noise (the
    difference to the runner-up is more than the two standard deviations added up)."""
    out = []
    levels = sorted({level["concurrency"] for r in runs for level in r.get("by_concurrency") or []})
    for value in levels:
        row: dict[str, Any] = {level_key((runs[0].get("config") or {}).get("load_type")): value}
        for metric, higher in JUDGED.items():
            found = []
            for r in runs:
                level = next((x for x in r.get("by_concurrency") or [] if x["concurrency"] == value), None)
                stat = ((level or {}).get("metrics") or {}).get(metric)
                if isinstance(stat, dict) and stat.get("mean") is not None:
                    found.append((stat["mean"], stat.get("std") or 0, r["id"]))
            if len(found) < 2:
                continue
            found.sort(reverse=higher)
            (best, best_sd, best_id), (second, second_sd, _) = found[0], found[1]
            clear = abs(best - second) > best_sd + second_sd
            row[metric] = f"run {best_id} best" + ("" if clear else " (within noise: not a real difference)")
        out.append(row)
    return out


async def compare_runs(app: AppClient, args: dict) -> Any:
    ids = [int(i) for i in args.get("run_ids") or []][:8]
    if len(ids) < 2:
        raise ToolError("Give at least 2 run ids")
    runs = await app.get("/compare", {"ids": ",".join(map(str, ids))})
    configs = [config_brief(r.get("config") or {}) for r in runs]
    # Settings that differ between the runs: their numbers are then not directly comparable.
    keys = sorted({k for c in configs for k in c})
    different = {k: [c.get(k) for c in configs] for k in keys if len({json.dumps(c.get(k)) for c in configs}) > 1}
    names = None if args.get("all_metrics") else COMPARE_METRICS
    best = best_per_level(runs)
    # Conclusions first: if the result is long, the end is what gets cut.
    return {
        "verdict": verdict(best),
        "same_in_all_runs": same_in_all(runs),
        "settings_that_differ": different,
        "best_per_level": best,
        "runs": [compared_run(r, bool(args.get("all_metrics")), names) for r in runs],
    }


def verdict(best: list[dict]) -> list[str]:
    """One line per judged metric: at how many levels a run is clearly best, and where it is only noise.
    The small model named a "winner" from a few lucky levels when it had to count this itself."""
    lines = []
    for metric in JUDGED:
        clear: dict[str, list] = {}
        noise = []
        for row in best:
            text = row.get(metric)
            if not text:
                continue
            level = next(iter(row.values()))
            if "within noise" in text:
                noise.append(level)
            else:
                clear.setdefault(text.split(" best")[0], []).append(level)
        total = len(noise) + sum(len(v) for v in clear.values())
        if not total:
            continue
        parts = [
            f"{run} clearly best at {len(levels)} of {total} levels ({', '.join(map(str, levels))})"
            for run, levels in clear.items()
        ]
        if noise:
            parts.append(f"no real difference (within noise) at {len(noise)} of {total} levels")
        lines.append(f"{metric}: " + "; ".join(parts))
    return lines


def same_in_all(runs: list[dict]) -> dict:
    """Key settings that are the same in every compared run (a run name may claim otherwise)."""

    def key_settings(run: dict) -> dict:
        config = run.get("config") or {}
        return {
            "engine": config.get("engine"),
            "load_type": config.get("load_type"),
            "max_tokens": config.get("max_tokens"),
            "repetitions": config.get("repetitions"),
            "server_metrics_recorded": bool((config.get("vllm") or {}).get("enabled")),
            "model": run.get("model"),
        }

    first, *rest = [key_settings(r) for r in runs]
    return {k: v for k, v in first.items() if all(other[k] == v for other in rest)}


def compared_run(run: dict, all_metrics: bool, names: list[str] | None) -> dict:
    load_type = (run.get("config") or {}).get("load_type")
    levels = run.get("by_concurrency") or []
    out = {
        "id": run["id"],
        "name": run["name"],
        "label": run.get("variant"),
        "model": run.get("model"),
        "endpoint": run.get("endpoint_name"),
        "suite": run.get("suite_name"),
        "engine": run.get("engine"),
        "status": run.get("status"),
        "server_metrics_recorded": bool(((run.get("config") or {}).get("vllm") or {}).get("enabled")),
        "levels": [level_brief(level, all_metrics, load_type, names or KEY_METRICS) for level in levels],
    }
    effect = cache_effect(levels)
    if effect:
        out["cache_effect"] = effect
    return out


# ask_user options_from: the lists the app fills itself (MCP elicitation: the server builds the question),
# so names, ids and status are real. A small model invented options and mixed up ids (AI check 2026-11-28).
CHOICE_LISTS = ("endpoints", "suites", "prompt_sets", "system_prompts", "agents")
CHOICES_MAX = 8


async def choice_options(app: AppClient, source: str, ids: list, recommended) -> list[dict]:
    """Options for ask_user from the app's data: built-in or online first, the recommended one first of all."""
    if source == "endpoints":
        items = [
            {"id": e["id"], "label": e["name"], "explanation": e.get("model") or ""}
            for e in await app.get("/endpoints")
            if not e["ai_only"]
        ]
    elif source == "suites":
        items = [
            {
                "id": s["id"],
                "label": s["name"],
                "explanation": ("built-in · " if s.get("locked") else "") + short(s.get("description") or "", 80),
                "first": bool(s.get("locked")),
            }
            for s in await app.get("/suites?brief=true")
        ]
    elif source == "prompt_sets":
        items = [
            {
                "id": s["id"],
                "label": s["name"],
                "explanation": ("built-in · " if s.get("locked") else "")
                + f"{s.get('count', 0)} prompts"
                + (f" · {s['pictures']} pictures" if s.get("pictures") else ""),
                "first": bool(s.get("locked")),
            }
            for s in await app.get("/prompt-sets")
        ]
    elif source == "system_prompts":
        items = [
            {
                "id": s["id"],
                "label": s["name"],
                "explanation": ("built-in · " if s.get("locked") else "") + short(s.get("preview") or "", 80),
                "first": bool(s.get("locked")),
            }
            for s in await app.get("/system-prompts")
        ]
    else:
        hints = {"offline": "offline: the test waits until it is back", "needs_token": "waits for a sign-up token"}
        items = [
            {
                "id": a["id"],
                "label": a["name"],
                "explanation": hints.get(a["status"], a["status"]),
                "first": a["status"] in ("online", "busy"),
            }
            for a in await app.get("/agents/names")
            if a["status"] != "off"
        ]
    wanted = [int(i) for i in ids or [] if str(i).isdigit()]
    if wanted:
        items = [i for i in items if i["id"] in wanted]
    items.sort(key=lambda i: (i["id"] != recommended, not i.pop("first", False)))
    if items and items[0]["id"] == recommended:
        items[0]["label"] += " (recommended)"
    return items[:CHOICES_MAX]


async def one_suite(app: AppClient, suite_id) -> dict:
    """One suite as its window gets it: a suite of prompt sets with its prompts counted, not copied."""
    response = await app.call("GET", f"/suites/{int(suite_id or 0)}")
    if response.status_code >= 400:
        raise ToolError(f"No suite with id {suite_id}. Next: list_items kind suites for the real ids.")
    return response.json()


async def list_suites(app: AppClient, args: dict) -> Any:
    suites = await app.get("/suites?brief=true")
    text = (args.get("search") or "").lower()
    if text:
        suites = [s for s in suites if text in f"{s['name']} {s['description']}".lower()]
    out = []
    for s in suites:
        c = s["config"]
        load = c.get("cache_counts") if c.get("load_type") == "kv_cache" else c.get("concurrency_levels")
        out.append(
            {
                "id": s["id"],
                "name": s["name"],
                "description": short(s["description"], 150),
                "built_in": s["locked"],
                "engine": c.get("engine"),
                "load_type": c.get("load_type", "concurrency"),
                "levels": load,
                "load_mode": c.get("load_mode"),
                "repetitions": c.get("repetitions"),
                "max_tokens": c.get("max_tokens"),
                "prompts": c.get("prompt_count", 0),
                "server_metrics": bool((c.get("vllm") or {}).get("enabled")),
            }
        )
    return {"suites": out}


async def get_suite(app: AppClient, args: dict) -> Any:
    suite = await one_suite(app, args["suite_id"])
    return {**{k: suite[k] for k in ("id", "name", "description", "locked")}, "config": config_brief(suite["config"])}


async def list_endpoints(app: AppClient, args: dict) -> Any:
    keys = ["id", "name", "base_url", "model", "has_api_key", "notes"]
    endpoints = await app.get("/endpoints")
    return {
        "endpoints": [{**{k: e.get(k) for k in keys}, "usable_for_test_runs": not e["ai_only"]} for e in endpoints],
        "note": "Endpoints with usable_for_test_runs false are only for the AI assistant: never offer them for runs.",
    }


async def list_prompt_sets(app: AppClient, args: dict) -> Any:
    keys = ["id", "name", "description", "count", "pictures", "characters"]
    sets = sorted(await app.get("/prompt-sets"), key=lambda s: not s.get("locked"))
    # Built-in first and named so: with copies like "HumanEval (copy)" listed first, the model took a copy.
    return {
        "prompt_sets": [
            {**{k: s.get(k) for k in keys}, "built_in": bool(s.get("locked")), "preview": short(s.get("preview"), 150)}
            for s in sets
        ]
    }


async def list_system_prompts(app: AppClient, args: dict) -> Any:
    keys = ["id", "name", "description", "characters"]
    rows = sorted(await app.get("/system-prompts"), key=lambda s: not s.get("locked"))
    return {
        "system_prompts": [
            {**{k: s.get(k) for k in keys}, "built_in": bool(s.get("locked")), "preview": short(s.get("preview"), 150)}
            for s in rows
        ]
    }


async def get_prompt_set(app: AppClient, args: dict) -> Any:
    found = await app.get(f"/prompt-sets/{int(args['set_id'])}")
    limit = max(1, min(int(args.get("max_prompts") or 5), 50))
    prompts = found.get("prompts") or []
    return {
        **{k: found.get(k) for k in ("id", "name", "description", "count", "pictures", "characters")},
        "prompts": [short(p, 400) for p in prompts[:limit]],
    }


async def list_planned_tests(app: AppClient, args: dict) -> Any:
    return {"planned_tests": await app.get("/schedules")}


async def get_suite_defaults(app: AppClient, args: dict) -> Any:
    return await app.get("/settings/suite-defaults")


async def app_help(app: AppClient, args: dict) -> Any:
    topic = args.get("topic", "")
    if topic not in HELP_TOPICS:
        raise ToolError(f"Unknown topic. Next: app_help with one of: {', '.join(HELP_TOPICS)}")
    return HELP_TOPICS[topic]


async def test_endpoint(app: AppClient, args: dict) -> Any:
    response = await app.call("POST", f"/endpoints/{int(args['endpoint_id'])}/test")
    if response.status_code >= 400:
        raise ToolError(
            f"HTTP {response.status_code}: {error_text(response)}. Next: check the ids with a list tool and try once more; "
            "if it fails again, tell the user what failed."
        )
    return response.json()


NOT_AVAILABLE = "This path is not available to the assistant. Next: use the list_, get_ or propose_ tools."


def checked_path(raw: Any) -> str:
    """The API path the model asked for, as it will be called; ToolError for a blocked or unsafe one."""
    path = "/" + str(raw or "").lstrip("/")
    if path.startswith("/api/"):
        path = path.removeprefix("/api")
    route = path.split("?")[0]
    if UNSAFE_PATH.search(route) or BLOCKED_PATHS.search(route) or "/export" in route:
        raise ToolError(NOT_AVAILABLE)
    return path


async def api_get(app: AppClient, args: dict) -> Any:
    return await app.get(checked_path(args.get("path")))


# ------------------------------------------------------------------ proposals


@dataclass
class Proposal:
    """What a Confirm would send: shown on the card, kept on the server, run only on Confirm."""

    title: str  # "Create suite", "Start run" ...
    summary: list[str]  # bullet lines for the card
    method: str
    path: str
    body: Any = None
    name_field: str | None = None  # the body key the card lets the user rename ("name")
    api_key_field: bool = False  # the card has an API key box (endpoints)
    form: dict | None = None  # "Open in form": {"kind": "suite" | "run", "data": ...}
    danger: bool = False
    action: str = ""  # written by the app from method and path, always shown: the model cannot word it
    facts: list[str] | None = None  # written by the app from the body: role, groups, address, tasks

    def __post_init__(self):
        self.action = self.action or describe_action(self.method, self.path)
        if self.facts is None:
            self.facts = body_facts(self.body)
        self.danger = self.danger or bool(body_tasks(self.body))

    def as_dict(self) -> dict:
        return dict(self.__dict__)


FACTS_MAX = 12  # lines on a card; more tasks are counted in the last line


def body_tasks(body: Any) -> list[tuple[str, dict]]:
    """Every kubectl, helm or curl task in a body: ("before" | "after", task), also inside entries."""
    if not isinstance(body, dict):
        return []
    holders = [body, *[e for e in body.get("entries") or [] if isinstance(e, dict)]]
    return [
        (when, task)
        for holder in holders
        for when in ("before", "after")
        for task in holder.get(f"tasks_{when}") or []
        if isinstance(task, dict)
    ]


def body_facts(body: Any, group_names: dict[int, str] | None = None) -> list[str]:
    """What the body changes that matters most, in the app's words (never the model's): the role,
    the groups, the addresses, a new password (never its value) and each task's command."""
    if not isinstance(body, dict):
        return []
    facts = []
    if body.get("role"):
        facts.append(f"Role: {body['role']}")
    if isinstance(body.get("group_ids"), list):
        names = [(group_names or {}).get(g, f"#{g}") for g in body["group_ids"]]
        facts.append("Groups: " + (", ".join(map(str, names)) or "none"))
    if body.get("base_url"):
        facts.append(f"Address: {body['base_url']}")
    if body.get("metrics_url"):
        facts.append(f"Metrics address: {body['metrics_url']}")
    if "password" in body:
        facts.append("Sets a new password (not shown)")
    tasks = body_tasks(body)
    for when, task in tasks[:FACTS_MAX]:
        facts.append(f"Task {when} the run: {task.get('tool', '?')} {task.get('line', '')}".strip()[:300])
    if len(tasks) > FACTS_MAX:
        facts.append(f"... and {len(tasks) - FACTS_MAX} more tasks (see What will be sent)")
    return facts


async def suite_base(app: AppClient, args: dict) -> dict:
    """The config a new suite starts from: another suite's, or the Suite defaults."""
    if args.get("based_on_suite_id"):
        return dict((await one_suite(app, args["based_on_suite_id"]))["config"])
    defaults = dict(await app.get("/settings/suite-defaults"))
    kv_cache = defaults.pop("kv_cache", None) or {}
    # The load type asked for, else the one new suites start with (Settings -> Suite defaults).
    defaults["load_type"] = (args.get("config") or {}).get("load_type") or defaults.get("load_type", "concurrency")
    if defaults["load_type"] == "kv_cache":
        # A KV cache filling suite starts from its own section of the defaults (as in the suite window).
        defaults.update(kv_cache, warmup_requests=0, random_order=False)
    return defaults


# What the model hears when a suite has no prompts yet. It used to get only the validation message, try
# again and make up a single prompt.
NO_PROMPTS = (
    "This suite has no prompts yet. Call ask_user with options_from prompt_sets "
    "(recommend one; the built-in sets are fine), then propose_suite again with config "
    '{"prompt_source": "saved", "prompt_set_ids": [...]}. Do not make up prompts: typed prompts only '
    "when the user gave them."
)


# Setting names models used that the suite does not have, with what they meant.
SETTING_FIXES = {
    "levels": '"concurrency_levels"',
    "concurrency": '"concurrency_levels"',
    "server_metrics": '"vllm": {"enabled": true}',
    "vllm_metrics": '"vllm": {"enabled": true}',
    "prompt_sets": '"prompt_set_ids"',
}


def unknown_settings(config: dict, model) -> None:
    """Refuse names the suite does not have: they used to be dropped without a word, so the defaults went
    on the card instead of what the user asked for."""
    known = set(model.model_fields)
    wrong = []
    for key in config:
        if key in known:
            continue
        close = difflib.get_close_matches(key, known, n=1)
        fix = SETTING_FIXES.get(key) or (f'"{close[0]}"' if close else "")
        wrong.append(f'"{key}"' + (f" (use {fix})" if fix else ""))
    if wrong:
        raise ToolError(
            "Unknown suite settings: "
            + ", ".join(wrong)
            + ". Use the exact names (app_help suite_settings) and propose again."
        )


async def system_prompt_summary(app: AppClient, config: dict) -> str:
    if config["system_prompt_source"] == "saved":
        names = {s["id"]: s["name"] for s in await app.get("/system-prompts")}
        return names.get(config["system_prompt_id"], f"#{config['system_prompt_id']}")
    if config["system_prompt_source"] == "custom":
        return f"typed, {len(config['system_prompt']):,} characters"
    return "none"


async def propose_suite(app: AppClient, args: dict) -> Proposal:
    from .api import SuiteConfig  # here, not at the top: api imports nothing from the assistant

    asked = dict(args.get("config") or {})
    if isinstance(asked.get("prompt_set_id"), int) and "prompt_set_ids" not in asked:
        # The most common wrong name: one id for the list of ids.
        asked["prompt_set_ids"] = [asked.pop("prompt_set_id")]
    unknown_settings(asked, SuiteConfig)
    config = await suite_base(app, {**args, "config": asked})
    # Nested settings (vllm, guidellm, aiperf) are merged, not replaced: {"vllm": {"interval_s": 2}} used to
    # switch the server metrics off because "enabled" was missing.
    for key, value in asked.items():
        base = config.get(key)
        config[key] = {**base, **value} if isinstance(base, dict) and isinstance(value, dict) else value
    prompts = config.get("prompts")
    typed = isinstance(prompts, list) and any(isinstance(p, str) and p.strip() for p in prompts)
    if not typed and not config.get("prompt_set_ids"):
        raise ToolError(NO_PROMPTS)
    if not typed and asked.get("prompt_set_ids") and "prompt_source" not in asked:
        # Models give the sets and leave out the source; the defaults start with typed prompts.
        config["prompt_source"] = "saved"
    try:
        config = SuiteConfig(**config).model_dump()
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ToolError(
            f"The config is not valid: {problems}. Next: fix only these (names: app_help suite_settings) and propose once more."
        ) from exc
    body = {"name": args.get("name") or "New suite", "description": args.get("description") or "", "config": config}
    suite_id = args.get("suite_id")
    load = config["cache_counts"] if config["load_type"] == "kv_cache" else config["concurrency_levels"]
    if config["prompt_source"] == "custom":
        prompts = f"{len(config['prompts'])} typed prompts"
    else:
        names = {s["id"]: s["name"] for s in await app.get("/prompt-sets")}
        prompts = "prompt sets " + ", ".join(names.get(i, f"#{i}") for i in config["prompt_set_ids"])
    return Proposal(
        title="Change suite" if suite_id else "Create suite",
        summary=[
            f"Engine: {config['engine']}, {config['api_mode']} API",
            f"Load: {config['load_type']} {load}"
            + (f", {config['load_mode']}" if config["load_type"] == "concurrency" else ""),
            f"Prompts: {prompts}, max {config['max_tokens']} output tokens",
            f"System prompt: {await system_prompt_summary(app, config)}",
            f"Repetitions: {config['repetitions']}, warm-up {config['warmup_requests']} requests",
            f"Server metrics: {'on' if config['vllm']['enabled'] else 'off'}",
        ],
        method="PUT" if suite_id else "POST",
        path=f"/suites/{int(suite_id)}" if suite_id else "/suites",
        body=body,
        name_field="name",
        form={"kind": "suite", "data": {**body, "suite_id": int(suite_id) if suite_id else None}},
    )


def choose_agent(agent_list: list[dict], agent_id) -> dict:
    """The agent a proposed run uses: the one named, or the only one there is."""
    if agent_id:
        found = next((a for a in agent_list if a["id"] == int(agent_id)), None)
        if not found:
            raise ToolError(f"No agent with id {agent_id}. Next: ask_user with options_from agents.")
        return found
    if len(agent_list) == 1:
        return agent_list[0]
    if not agent_list:
        raise ToolError(
            "There is no agent to run tests. Next: tell the user an admin must connect one (Settings -> Agents says how)."
        )
    names = ", ".join(f"{a['name']} (#{a['id']}, {a['status']})" for a in agent_list)
    raise ToolError(f"Several agents can run it; ask the user which and give agent_id: {names}")


async def propose_run(app: AppClient, args: dict) -> Proposal:
    suite = await one_suite(app, args.get("suite_id"))
    endpoints = {e["id"]: e for e in await app.get("/endpoints")}
    entries = []
    for line in args.get("endpoints") or []:
        endpoint = endpoints.get(int(line.get("endpoint_id") or 0))
        if not endpoint:
            raise ToolError(
                f"No endpoint with id {line.get('endpoint_id')}. Next: ask_user with options_from endpoints."
            )
        if endpoint["ai_only"]:
            raise ToolError(
                f"Endpoint '{endpoint['name']}' is for the AI assistant only, not for test runs. Next: ask_user with options_from endpoints."
            )
        label = line.get("label") or ""
        label = "" if label == endpoint["name"] else label  # the endpoint's own name is shown anyway
        entries.append({"endpoint_id": endpoint["id"], "name": label, "fields": line.get("request_fields") or {}})
    if not entries:
        raise ToolError("Give at least one endpoint")
    when = args.get("when") or "now"
    agent = choose_agent(await app.get("/agents/names"), args.get("agent_id"))
    body = {"name": args.get("name") or suite["name"], "suite_id": suite["id"], "entries": entries}
    body["agent_id"] = agent["id"]
    body["notes"] = args.get("notes") or ""
    lines = [
        f"Suite: {suite['name']} (#{suite['id']})",
        *suite_key_lines(suite["config"]),
        *[
            f"Endpoint: {endpoints[e['endpoint_id']]['name']}" + (f" · {e['name']}" if e["name"] else "")
            for e in entries
        ],
        f"Agent: {agent['name']}"
        + (
            ""
            if agent.get("status") in ("online", "busy", None)
            else f" (⚠ {agent['status']}: the test waits until it is back)"
        ),
    ]
    if when == "later":
        if not args.get("start_at"):
            raise ToolError("Give start_at (ISO time with time zone) for a planned test")
        repeat = args.get("repeat") or "once"
        cron = (args.get("cron") or "") if repeat == "custom" else ""  # presets are made from the start time
        body.update({"run_at": args["start_at"], "repeat": repeat, "cron": cron})
        lines.append(f"Starts: {args['start_at']}, repeat: {body['repeat']} {body['cron']}".strip())
        path, title = "/schedules", "Plan test"
    else:
        body["save_only"] = when == "save"
        lines.append("Starts: now" if when == "now" else "Saved for later (starts when someone presses Run)")
        path, title = "/runs", "Start run" if when == "now" else "Save run"
    form_data = {k: body[k] for k in ("name", "suite_id", "notes", "entries", "agent_id")}
    # The New run window's "When to start": now, saved (for later) or later (planned).
    form_data["when"] = {"save": "saved", "later": "later"}.get(when, "now")
    if when == "later":
        form_data.update({"start_at": body["run_at"], "repeat": body["repeat"], "cron": body["cron"]})
    form = {"kind": "run", "data": form_data}
    return Proposal(title=title, summary=lines, method="POST", path=path, body=body, name_field="name", form=form)


async def same_address_note(app: AppClient, body: dict, endpoint_id) -> list[str]:
    """As the endpoint window (owner, 2026-12-04/05; runs wait per endpoint), for a new or changed address or model:
    another endpoint with the same address AND model name refuses the card (the API refuses it too); one with
    only the same address adds a warning line."""

    def model_at(endpoint: dict) -> tuple[str, str]:
        return server_key(endpoint["base_url"]), (endpoint.get("model") or "").strip()

    own = int(endpoint_id) if endpoint_id else None
    endpoints = await app.get("/endpoints")
    if any(e["id"] == own and model_at(e) == model_at(body) for e in endpoints):
        return []  # unchanged address and model
    others = [e for e in endpoints if e["id"] != own and model_at(e)[0] == model_at(body)[0]]
    same_model = [e["name"] for e in others if model_at(e) == model_at(body)]
    if same_model:
        raise ToolError(
            f'"{same_model[0]}" already has this address and model name, so this endpoint cannot be saved. '
            "Next: use that endpoint, or propose another address or model name."
        )
    if not others or any(e["id"] == own and model_at(e)[0] == model_at(body)[0] for e in endpoints):
        return []
    names = [e["name"] for e in others]
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return [
        f"Same address as {', '.join(names[:3])}{more}: runs of different endpoints can run at the same time, "
        "so tests on one server can overlap and change each other's results (fine for an AI gateway that sends "
        "each model to its own server)"
    ]


async def propose_endpoint(app: AppClient, args: dict) -> Proposal:
    for field in ("name", "notes"):  # the model once copied the user's key into the notes
        if KEY_LIKE.search(str(args.get(field) or "")):
            raise ToolError(
                f"Do not put an API key in '{field}': the user types the key on the confirm card. Propose again without it."
            )
    keys = ["name", "base_url", "model", "metrics_url", "tls_verify", "notes", "ai_default", "ai_only"]
    body = {k: args[k] for k in keys if k in args}
    endpoint_id = args.get("endpoint_id")
    if endpoint_id:
        current = next((e for e in await app.get("/endpoints") if e["id"] == int(endpoint_id)), None)
        if not current:
            raise ToolError(f"No endpoint with id {endpoint_id}. Next: ask_user with options_from endpoints.")
        body = {**{k: current[k] for k in keys}, **body, "api_key": None}  # None = keep the stored key
    if not body.get("name") or not body.get("base_url"):
        raise ToolError("Give name and base_url")
    summary = [f"URL: {body['base_url']}", f"Model: {body.get('model') or '(the server’s first model)'}"]
    return Proposal(
        title="Change endpoint" if endpoint_id else "Add endpoint",
        summary=summary + await same_address_note(app, body, endpoint_id),
        method="PUT" if endpoint_id else "POST",
        path=f"/endpoints/{int(endpoint_id)}" if endpoint_id else "/endpoints",
        body=body,
        name_field="name",
        api_key_field=True,
    )


async def propose_prompt_set(app: AppClient, args: dict) -> Proposal:
    prompts = [p for p in args.get("prompts") or [] if str(p).strip()]
    if not prompts:
        raise ToolError("Give at least one prompt")
    body = {
        "name": args.get("name") or "New prompt set",
        "description": args.get("description") or "",
        "prompts": prompts,
    }
    return Proposal(
        title="Create prompt set",
        summary=[
            "Prompts as the AI wrote them: check them before you confirm",
            f"{len(prompts)} prompts",
            *[f"“{short(p, 80)}”" for p in prompts[:3]],
        ],
        method="POST",
        path="/prompt-sets",
        body=body,
        name_field="name",
    )


# Plain names of what a path changes, for the card's own line.
THINGS = {
    "runs": "run",
    "suites": "suite",
    "endpoints": "endpoint",
    "prompt-sets": "prompt set",
    "schedules": "planned test",
    "users": "user",
    "groups": "group",
    "agents": "agent",
    "kubeconfigs": "kubeconfig",
    "ca-certs": "trusted certificate",
}
VERBS = {"DELETE": "Deletes", "PUT": "Changes", "PATCH": "Changes", "POST": "Creates"}
# Changes to who may do what, or to the whole app, get the red Confirm like deletes.
SENSITIVE = re.compile(r"^/(users|groups|settings|agents|kubeconfigs)(/|$)")


def describe_action(method: str, path: str) -> str:
    """What a confirmed card does, from its method and path only: "Deletes run #5"."""
    parts = [part for part in path.split("?")[0].split("/") if part]
    if parts and parts[0] == "settings":
        parts = parts[1:]
        if parts and parts[0] in THINGS:
            return describe_action(method, "/" + "/".join(parts))
        return "Changes the settings" + (": " + " ".join(parts).replace("-", " ") if parts else "")
    thing = THINGS.get(parts[0], parts[0].replace("-", " ")) if parts else "the app"
    if len(parts) == 1:
        return f"Creates a {thing}" if method == "POST" else f"{VERBS.get(method, method)} {thing}"
    target = f"{thing} #{parts[1]}" if parts[1].isdigit() else f"{thing} {parts[1]}"
    if thing == "run" and parts[2:] == ["cancel"]:
        return f"Cancels {target} and every other run of its test that has not finished"
    if thing == "run" and parts[2:] == ["run-again"]:
        return f"Runs the whole test of {target} again, in place: its old results are deleted"
    if thing == "run" and parts[2:] == ["test"] and method == "DELETE":
        return f"Deletes every run of the test of {target}, with all results"
    if method == "DELETE" and len(parts) > 2:  # never hide that something is deleted
        return f"Deletes {' '.join(parts[2:])} of {target}"
    if len(parts) > 2:
        action = " ".join(parts[2:]).replace("-", " ")
        return f"{action[0].upper()}{action[1:]}s {target}" if len(parts) == 3 else f"{action.capitalize()}: {target}"
    return f"{VERBS.get(method, method)} {target}"


def is_dangerous(method: str, path: str) -> bool:
    path = path.split("?")[0]
    return method == "DELETE" or path.endswith("/cancel") or bool(SENSITIVE.search(path))


NO_BASH = (
    "The AI assistant can't add bash tasks. Tell the user to add the bash task themselves in "
    "New run, under Other tasks; do not propose it again."
)


def has_bash_task(value: Any) -> bool:
    """A task anywhere in a request body that runs a bash script."""
    if isinstance(value, dict):
        return value.get("tool") == "bash" or any(has_bash_task(v) for v in value.values())
    if isinstance(value, list):
        return any(has_bash_task(v) for v in value)
    return False


async def propose_change(app: AppClient, args: dict) -> Proposal:
    method = str(args.get("method", "")).upper()
    if method not in ("POST", "PUT", "PATCH", "DELETE"):
        raise ToolError("method must be POST, PUT, PATCH or DELETE (use the read tools to look)")
    if has_bash_task(args.get("body")):
        raise ToolError(NO_BASH)
    path = checked_path(args.get("path"))
    if method == "DELETE":  # say so now instead of a card that ends in "403" (the API checks again anyway)
        role = (await app.get("/auth/me")).get("role")
        if role != "admin":
            raise ToolError(
                f"Deleting needs the admin role; this user is a {role}. Tell the user so (an admin can delete it); "
                "do not propose it again."
            )
    if method in ("PATCH", "DELETE"):  # a card for something already gone would end in "404"
        found = await app.call("GET", path.split("?")[0])
        if found.status_code == 404:
            raise ToolError(f"{path} does not exist (any more). Read the current list with a tool and try again.")
    body = args.get("body")
    return Proposal(
        title=args.get("title") or f"{method} {path}",
        summary=[args.get("summary") or ""],
        method=method,
        path=path,
        body=body,
        danger=is_dangerous(method, path) or await moves_endpoint(app, method, path, body),
        facts=body_facts(body, await group_names(app, body)),
    )


ENDPOINT_PATH = re.compile(r"^/endpoints/(\d+)$")


async def moves_endpoint(app: AppClient, method: str, path: str, body: Any) -> bool:
    """A change of a saved endpoint's address: its requests (and its key) go somewhere else."""
    found = ENDPOINT_PATH.match(path.split("?")[0])
    if method not in ("PUT", "PATCH") or not found or not isinstance(body, dict) or "base_url" not in body:
        return False
    saved = next((e for e in await app.get("/endpoints") if e.get("id") == int(found.group(1))), None)
    return saved is None or str(body["base_url"]).rstrip("/") != str(saved.get("base_url", "")).rstrip("/")


async def group_names(app: AppClient, body: Any) -> dict[int, str]:
    if not isinstance(body, dict) or not isinstance(body.get("group_ids"), list):
        return {}
    try:
        return {g["id"]: g["name"] for g in await app.get("/groups")}
    except Exception:
        return {}  # the card then shows the numbers


# ------------------------------------------------------------------ the list


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    kind: str  # read | propose | ui
    run: Callable[[AppClient, dict], Awaitable[Any]] | None = None
    role: str = "reader"  # lowest role the tool is offered to (the API checks again)

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }


def obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or []}


INT = {"type": "integer"}
STR = {"type": "string"}
BOOL = {"type": "boolean"}


async def list_items(app: AppClient, args: dict) -> Any:
    """One tool for every list (MCP: fewer, broader tools are easier for a small model to choose from)."""
    kind = args.get("kind")
    if kind not in LISTS:
        raise ToolError(f"Unknown kind. Next: list_items with kind one of: {', '.join(LISTS)}")
    return await LISTS[kind](app, args)


LISTS = {
    "runs": list_runs,
    "suites": list_suites,
    "endpoints": list_endpoints,
    "prompt_sets": list_prompt_sets,
    "system_prompts": list_system_prompts,
    "planned_tests": list_planned_tests,
}

TOOLS = [
    Tool(
        "list_items",
        "List runs (newest first, each with its best level), suites, endpoints, prompt sets (built-in first), "
        "system prompts (built-in first) or planned tests.",
        obj(
            {
                "kind": {**STR, "enum": list(LISTS)},
                "search": {**STR, "description": "runs and suites: words in the name"},
                "status": {
                    **STR,
                    "enum": ["queued", "running", "paused", "saved", "completed", "failed", "cancelled"],
                    "description": "runs only",
                },
                "suite_id": {**INT, "description": "runs only"},
                "endpoint_id": {**INT, "description": "runs only"},
                "limit": {**INT, "description": "runs only, default 20"},
                "oldest_first": {**BOOL, "description": "runs only"},
            },
            ["kind"],
        ),
        "read",
        list_items,
    ),
    Tool(
        "get_run",
        "One run: its settings and results per level.",
        obj(
            {
                "run_id": INT,
                "all_metrics": {**BOOL, "description": "every metric instead of the key ones"},
                "include_stages": {**BOOL, "description": "also each stage (repetition x level)"},
            },
            ["run_id"],
        ),
        "read",
        get_run,
    ),
    Tool(
        "compare_runs",
        "2-8 runs per level, the settings that differ, and the best run per level (noise-aware).",
        obj({"run_ids": {"type": "array", "items": INT}, "all_metrics": BOOL}, ["run_ids"]),
        "read",
        compare_runs,
    ),
    Tool("get_suite", "One suite's settings.", obj({"suite_id": INT}, ["suite_id"]), "read", get_suite),
    Tool(
        "get_prompt_set",
        "One prompt set and its first prompts.",
        obj({"set_id": INT, "max_prompts": INT}, ["set_id"]),
        "read",
        get_prompt_set,
    ),
    Tool("get_suite_defaults", "Settings of a new suite.", obj({}), "read", get_suite_defaults),
    Tool(
        "app_help",
        "Explanation of settings and metrics, by topic.",
        obj({"topic": {**STR, "enum": list(HELP_TOPICS)}}, ["topic"]),
        "read",
        app_help,
    ),
    Tool(
        "test_endpoint",
        "Check that an endpoint answers (models, one tiny request, metrics page).",
        obj({"endpoint_id": INT}, ["endpoint_id"]),
        "read",
        test_endpoint,
        role="tester",
    ),
    Tool(
        "api_get",
        "GET another app API path, for example /runs/12/samples. Prefer the tools above.",
        obj({"path": STR}, ["path"]),
        "read",
        api_get,
    ),
    Tool(
        "propose_suite",
        "Propose a new suite, or a change to suite_id. Missing config fields come from based_on_suite_id or the defaults (field list: app_help suite_settings).",
        obj(
            {
                "name": STR,
                "description": STR,
                "config": {"type": "object", "description": "only the fields to set"},
                "based_on_suite_id": INT,
                "suite_id": {**INT, "description": "to change an existing suite"},
            },
            ["name", "config"],
        ),
        "propose",
        propose_suite,
        role="tester",
    ),
    Tool(
        "propose_run",
        "Propose a run, one entry per endpoint (max 8). when: now, save, or later (start_at = ISO time with time zone; repeat; cron only with repeat custom).",
        obj(
            {
                "name": STR,
                "suite_id": INT,
                "endpoints": {
                    "type": "array",
                    "items": obj(
                        {
                            "endpoint_id": INT,
                            "label": STR,
                            "request_fields": {"type": "object", "description": 'for example {"temperature": 0.7}'},
                        },
                        ["endpoint_id"],
                    ),
                },
                "notes": STR,
                "agent_id": {**INT, "description": "the agent that runs it; needed when there are several"},
                "when": {**STR, "enum": ["now", "save", "later"]},
                "start_at": STR,
                "repeat": {**STR, "enum": ["once", "hourly", "daily", "weekly", "custom"]},
                "cron": STR,
            },
            ["name", "suite_id", "endpoints"],
        ),
        "propose",
        propose_run,
        role="tester",
    ),
    Tool(
        "propose_endpoint",
        "Propose a new endpoint, or a change to endpoint_id. The API key is typed on the card.",
        obj(
            {
                "endpoint_id": INT,
                "name": STR,
                "base_url": {**STR, "description": "ends in /v1"},
                "model": STR,
                "metrics_url": STR,
                "tls_verify": BOOL,
                "notes": STR,
                "ai_default": BOOL,
                "ai_only": BOOL,
            }
        ),
        "propose",
        propose_endpoint,
        role="tester",
    ),
    Tool(
        "propose_prompt_set",
        "Propose a new prompt set.",
        obj({"name": STR, "description": STR, "prompts": {"type": "array", "items": STR}}, ["name", "prompts"]),
        "propose",
        propose_prompt_set,
        role="tester",
    ),
    Tool(
        "propose_change",
        'Propose another change, for example PATCH /runs/5 {"name": ...} or {"notes": ...}, POST /runs/5/cancel (the whole test), /runs/5/run-again, /runs/5/start, /runs/5/continue, PATCH /schedules/2 {"enabled": false}, DELETE /runs/5 (admin only).',
        obj(
            {
                "title": {**STR, "description": "short, for example 'Rename run'"},
                "summary": {**STR, "description": "one sentence: what happens"},
                "method": {**STR, "enum": ["POST", "PUT", "PATCH", "DELETE"]},
                "path": STR,
                "body": {"type": "object"},
            },
            ["title", "summary", "method", "path"],
        ),
        "propose",
        propose_change,
        role="tester",
    ),
    Tool(
        "ask_user",
        "Ask one question with 2-5 clickable options, recommended first. Use it for every choice. To pick an "
        "endpoint, suite, prompt set, system prompt or agent, give options_from instead of options: the app fills in the real list.",
        obj(
            {
                "question": STR,
                "options": {
                    "type": "array",
                    "items": obj(
                        {
                            "label": STR,
                            "explanation": STR,
                            "id": {**INT, "description": "the item's id, when it is one"},
                        },
                        ["label"],
                    ),
                },
                "multiple": {**BOOL, "description": "more than one option may be chosen"},
                "options_from": {**STR, "enum": list(CHOICE_LISTS)},
                "ids": {"type": "array", "items": INT, "description": "with options_from: only these"},
                "recommended_id": {**INT, "description": "with options_from: your pick, shown first"},
            },
            ["question"],
        ),
        "ui",
    ),
    Tool(
        "open_page",
        "Open an app page: /runs, /runs/<id>, /compare?ids=1,2, /planned, /suites, /endpoints.",
        obj({"path": STR}, ["path"]),
        "ui",
    ),
    Tool("start_new_chat", "Start a new, empty chat (only when the user asks).", obj({}), "ui"),
    Tool(
        "update_todo_list",
        "Show the user your plan as a checklist (requests with 3 or more steps). Send the whole list each time, "
        "with done: true for the finished steps.",
        obj(
            {
                "steps": {
                    "type": "array",
                    "items": obj({"text": STR, "done": BOOL}, ["text"]),
                }
            },
            ["steps"],
        ),
        "ui",
    ),
]

BY_NAME = {tool.name: tool for tool in TOOLS}
ROLE_RANK = {"reader": 0, "tester": 1, "admin": 2}


def tools_for(role: str) -> list[dict]:
    """The tools offered to a user: the ones their role can use (the API checks again on every call)."""
    rank = ROLE_RANK.get(role, -1)
    return [tool.schema() for tool in TOOLS if ROLE_RANK[tool.role] <= rank]
