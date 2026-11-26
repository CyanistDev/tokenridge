"""Prompt sets from open benchmarks, and easy test suites using them, that ship with the app
(see THIRD_PARTY_NOTICES.md).

Each JSON file is a list of {"name", "text", "description"}. At start-up each file becomes one
locked prompt set: it cannot be edited or deleted, only cloned into an editable copy.
"""

import json
from pathlib import Path

from sqlalchemy import select

from ..db import PromptSet, SessionLocal, Suite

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


# Built-in test suites: (name, description, prompt set). Easy checks: each prompt once per level,
# 3 repetitions, concurrency 1, 5 and 10, with GuideLLM.
# Built-in suites: one per engine, both with the two built-in prompt sets (MT-Bench, then HumanEval).
SUITE_SETS = ["MT-Bench", "HumanEval"]
SUITES = [
    (
        "Starter benchmark - GuideLLM",
        "guidellm",
        "Built-in. The MT-Bench (80) and HumanEval (164) prompts, each once per "
        "level; 3 repetitions at 1, 5 and 10 concurrent requests, GuideLLM, up to 256 output tokens.",
    ),
    (
        "Starter benchmark - AIPerf",
        "aiperf",
        "Built-in. The MT-Bench (80) and HumanEval (164) prompts, each once per "
        "level; 3 repetitions at 1, 5 and 10 concurrent requests, NVIDIA AIPerf, up to 256 output tokens.",
    ),
]
# Names of earlier built-in suites, renamed in place so their runs stay linked (2026-11-22).
OLD_SUITE_NAMES = {
    "MT-Bench easy check": "Starter benchmark - GuideLLM",
    "HumanEval easy check": "Starter benchmark - AIPerf",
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
        # 2. The prompt sets both suites use, in order.
        set_ids = [
            s.id for name in SUITE_SETS if (s := db.scalar(select(PromptSet).where(PromptSet.name == name))) is not None
        ]
        if len(set_ids) != len(SUITE_SETS):
            return 0
        # 3. Add or refresh each suite with the full config, as a suite saved in the app would have it.
        for name, engine, description in SUITES:
            config = SuiteConfig(
                engine=engine,
                prompt_source="saved",
                prompt_set_ids=set_ids,
                load_mode="prompts",
                repetitions=3,
                concurrency_levels=[1, 5, 10],
                max_tokens=256,
                unique_prompts=True,
                tags_per_level=True,
                random_order=True,
            ).model_dump()
            config = resolve_prompts(db, config)
            existing = db.scalar(select(Suite).where(Suite.name == name))
            if existing is None:
                db.add(Suite(name=name, description=description, config=config, locked=True, created_by="built-in"))
                added += 1
            elif existing.locked:
                existing.description, existing.config = description, config
        db.commit()
    return added
