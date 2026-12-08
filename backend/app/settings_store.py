"""Settings changed on the Settings page (as opposed to config.py: settings from .env), stored as JSON in the app_settings table.

Each setting has a key and defaults. Reading merges what was saved over the defaults, so a
setting added in a later version works without a database change.
  suite_defaults - starting values of the "New suite" form
  storage        - how long per-request details are kept
  planned_tests  - what to do with planned tests that were due while the app was off
(SSO has its own key and module: sso.py.)
"""

import copy

from sqlalchemy.orm import Session

from . import vllm_metrics
from .db import AppSetting

DEFAULTS: dict[str, dict] = {
    "suite_defaults": {
        "load_type": "concurrency",  # the load type a new suite starts with
        "engine": "aiperf",  # owner, 2026-12-06
        "max_tokens": 128,
        "concurrency_levels": [1, 2, 4, 8],
        "repetitions": 3,
        # On (owner, 2026-12-06): a server without a /metrics page still runs; its run says "Not available".
        "vllm": {
            "enabled": True,
            "interval_s": 1.0,
            "metrics": list(vllm_metrics.DEFAULT_METRICS),
        },
        "unique_prompts": True,  # avoid prefix-cache hits (unique tag per request)
        "tags_per_level": True,  # ... with different tags at each level and repetition
        "random_order": True,  # prompts in a new random order at each level and repetition
        # Starting values when a new suite's load type is "KV cache filling". At least 2 repetitions
        # (1 cold, 1+ warm). Its server metrics are the "vllm" above: one setting for both (owner, 2026-12-06).
        "kv_cache": {
            "max_tokens": 16,
            "repetitions": 3,
            "cache_counts": [10, 20, 50, 100, 1000],
            "cache_concurrency": 1,
        },
    },
    "storage": {"keep_details_days": 0},  # 0 = keep forever
    # Settings -> Audit log: off by default; when on, the event types it records (audit.py) and how long it
    # keeps them (0 = forever).
    "audit": {
        "enabled": False,
        "changes": True,
        "sign_ins": True,
        "failed_sign_ins": True,
        "agent_sign_ups": True,
        "keep_days": 365,
    },
    "planned_tests": {"missed": "wait", "wait_minutes": 5},
    # Settings -> Tasks. max_wait_minutes: the longest custom task (a pause's wait, a kubectl / helm /
    # curl task); max_run_minutes: the longest endpoint task (one run). 0 = no limit.
    # when_over: what a pause does when its wait is over (continue or cancel the rest of the set).
    # testers_use_tools: testers may use kubectl / helm / curl tasks too (default off: admins only).
    # bash_enabled: bash tasks may be used at all (default off: nobody); testers_use_bash: testers may use
    # them too (default off: admins only).
    # give_up_minutes: for tasks without their own time: how long a run keeps trying its endpoint, and
    # the time limit of a kubectl / helm / curl task.
    "pauses": {
        "max_wait_minutes": 60,
        "max_run_minutes": 0,
        "give_up_minutes": 2,
        "when_over": "continue",
        "testers_use_tools": False,
        "bash_enabled": False,
        "testers_use_bash": False,
    },
}


def get_setting(db: Session, key: str) -> dict:
    """Saved values over the defaults."""
    row = db.get(AppSetting, key)
    return {**copy.deepcopy(DEFAULTS[key]), **(row.value if row else {})}


def save_setting(db: Session, key: str, values: dict) -> dict:
    """Store new values (only keys that exist in the defaults) and return the full setting."""
    clean = {k: v for k, v in values.items() if k in DEFAULTS[key]}
    row = db.get(AppSetting, key)
    if row:
        row.value = {**row.value, **clean}
    else:
        db.add(AppSetting(key=key, value=clean))
    db.commit()
    return get_setting(db, key)
