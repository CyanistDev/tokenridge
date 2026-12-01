"""Prompt sets from open benchmarks, and easy test suites using them, that ship with the app
(see THIRD_PARTY_NOTICES.md).

Each JSON file is a list of {"name", "text", "description"}. At start-up each file becomes one
locked prompt set: it cannot be edited or deleted, only cloned into an editable copy.
"""

import json
from pathlib import Path

from sqlalchemy import select

from ..db import PromptSet, SessionLocal, Suite, SystemPrompt

# file -> (set name, description)
SETS = {
    "mt_bench.json": (
        "MT-Bench",
        "80 questions on writing, roleplay, reasoning, math, coding, extraction, "
        "STEM and humanities (first turn of each). From MT-Bench, FastChat, Apache-2.0.",
    ),
    "humaneval.json": (
        "HumanEval",
        "164 Python tasks: complete a function from its signature and docstring. From HumanEval, OpenAI, MIT.",
    ),
}


def builtin_prompts(file: str) -> list[str]:
    return [item["text"] for item in json.loads((Path(__file__).parent / file).read_text(encoding="utf-8"))]


def seed_builtin_sets() -> int:
    """Add the built-in sets that are missing and refresh existing ones (a newer app version may
    ship corrected prompts). A user set that happens to have the same name is left alone.
    Returns how many sets were added."""
    added = 0
    with SessionLocal() as db:
        for file, (name, description) in SETS.items():
            existing = db.scalar(select(PromptSet).where(PromptSet.name == name))
            prompts = builtin_prompts(file)
            if existing is None:
                db.add(
                    PromptSet(
                        name=name,
                        description=description,
                        prompts=prompts,
                        source=name,
                        locked=True,
                        created_by="built-in",
                    )
                )
                added += 1
            elif existing.locked:
                existing.description, existing.prompts, existing.source = description, prompts, name
        db.commit()
    return added


# Built-in system prompts: name -> (text, description, source).
SYSTEM_PROMPTS = {
    "Helpful assistant": (
        "You are a helpful assistant.",
        "The common short system prompt; the default system line of Qwen2.5's chat template.",
        "Qwen2.5 chat template",
    ),
}


def seed_builtin_system_prompts() -> int:
    """Add the built-in system prompts that are missing and refresh existing ones, like the built-in
    sets. A user's system prompt with the same name is left alone. Returns how many were added."""
    added = 0
    with SessionLocal() as db:
        for name, (text, description, source) in SYSTEM_PROMPTS.items():
            existing = db.scalar(select(SystemPrompt).where(SystemPrompt.name == name))
            if existing is None:
                db.add(
                    SystemPrompt(
                        name=name, description=description, text=text, source=source, locked=True, created_by="built-in"
                    )
                )
                added += 1
            elif existing.locked:
                existing.text, existing.description, existing.source = text, description, source
        db.commit()
    return added


# Built-in test suites, all with the two built-in prompt sets (MT-Bench, then HumanEval):
# (name, description, settings). The concurrency benchmarks: each prompt once per level, 3 repetitions at
# concurrency 1, 5 and 10. The KV cache test: GuideLLM (AIPerf's throughput is off on very short
# stages). The stress test: AIPerf (it starts the prompt list again when it runs out and lets running
# requests finish when the time is up; GuideLLM ends early and cancels them).
SUITE_SETS = ["MT-Bench", "HumanEval"]
STARTER = {
    "load_mode": "prompts",
    "repetitions": 3,
    "concurrency_levels": [1, 5, 10],
    "max_tokens": 256,
    "unique_prompts": True,
    "tags_per_level": True,
    "random_order": True,
}
SUITES = [
    (
        "Built-in Concurrency benchmark - GuideLLM",
        "Built-in. The MT-Bench (80) and HumanEval (164) prompts, each once per "
        "level; 3 repetitions at 1, 5 and 10 concurrent requests, GuideLLM, up to 256 output tokens.",
        dict(STARTER, engine="guidellm"),
    ),
    (
        "Built-in Concurrency benchmark - AIPerf",
        "Built-in. The MT-Bench (80) and HumanEval (164) prompts, each once per "
        "level; 3 repetitions at 1, 5 and 10 concurrent requests, NVIDIA AIPerf, up to 256 output tokens.",
        dict(STARTER, engine="aiperf"),
    ),
    (
        "Built-in KV cache benchmark - GuideLLM",
        "Built-in. How many different prompts the server keeps in its prefix cache: 10, 20, 50, 100 and "
        "1000 unique prompts (from MT-Bench and HumanEval), each count sent 3 times (1 cold, 2 warm) at "
        "concurrency 1, 16 output tokens, server metrics on (the hit rate needs them). GuideLLM.",
        {
            "engine": "guidellm",
            "load_type": "kv_cache",
            "cache_counts": [10, 20, 50, 100, 1000],
            "cache_concurrency": 1,
            "repetitions": 3,
            "max_tokens": 16,
            "warmup_requests": 0,
            "unique_prompts": True,
            "random_order": False,
            "vllm": {"enabled": True},
        },
    ),
    (
        "Built-in Stress benchmark - AIPerf",
        "Built-in. A ramp to find where the server struggles: 50, 100, 200, 350 and 500 concurrent "
        "requests, 2 minutes each (10 minutes), MT-Bench and HumanEval prompts, 1 repetition, up to 256 "
        "output tokens. Running requests finish when a level's time is up. NVIDIA AIPerf.",
        {
            "engine": "aiperf",
            "concurrency_levels": [50, 100, 200, 350, 500],
            "load_mode": "duration",
            "duration_seconds": 120,
            "duration_end": "finish",
            "repetitions": 1,
            "max_tokens": 256,
            "unique_prompts": True,
            "tags_per_level": True,
            "tags_per_stream_second": 0.2,
            "random_order": True,
        },
    ),
]
# Names of earlier built-in suites, renamed in place so their runs stay linked (2026-11-22, 2026-11-28).
OLD_SUITE_NAMES = {
    "MT-Bench easy check": "Built-in Concurrency benchmark - GuideLLM",
    "HumanEval easy check": "Built-in Concurrency benchmark - AIPerf",
    "Starter benchmark - GuideLLM": "Built-in Concurrency benchmark - GuideLLM",
    "Starter benchmark - AIPerf": "Built-in Concurrency benchmark - AIPerf",
    "Starter KV cache test - GuideLLM": "Built-in KV cache benchmark - GuideLLM",
    "Stress test - AIPerf": "Built-in Stress benchmark - AIPerf",
}


def seed_builtin_suites() -> int:
    """Add the built-in suites that are missing and refresh existing ones (after the built-in
    prompt sets, which they use). A user suite with the same name is left alone."""
    from ..api import SuiteConfig  # here, not at the top: api imports this module's package
    from ..scheduling import resolve_prompts

    added = 0
    with SessionLocal() as db:
        # 1. Rename earlier built-in suites to the new names (only when the new name is still free).
        for old_name, new_name in OLD_SUITE_NAMES.items():
            old = db.scalar(select(Suite).where(Suite.name == old_name, Suite.locked.is_(True)))
            if old is not None and db.scalar(select(Suite).where(Suite.name == new_name)) is None:
                old.name = new_name
        db.flush()
        # 2. The prompt sets every built-in suite uses, in order.
        set_ids = [
            s.id for name in SUITE_SETS if (s := db.scalar(select(PromptSet).where(PromptSet.name == name))) is not None
        ]
        if len(set_ids) != len(SUITE_SETS):
            return 0
        # 3. Add or refresh each suite with the full config, as a suite saved in the app would have it.
        for name, description, settings in SUITES:
            config = SuiteConfig(prompt_source="saved", prompt_set_ids=set_ids, **settings).model_dump()
            config = resolve_prompts(db, config)
            existing = db.scalar(select(Suite).where(Suite.name == name))
            if existing is None:
                db.add(Suite(name=name, description=description, config=config, locked=True, created_by="built-in"))
                added += 1
            elif existing.locked:
                existing.description, existing.config = description, config
        db.commit()
    return added
