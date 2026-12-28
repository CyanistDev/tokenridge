"""Revisions of test suites, prompt sets and system prompts (owner, 2026-12-27): every save that changes
something keeps one, and each of their windows lists them (what changed, who, when, which runs used it).

A run points to the revisions it used, in config["revision_ids"]: the suite's, each chosen prompt set's in the
suite's order, then the saved system prompt's. Its prompts are the prompt ids of those revisions, joined in
that order (prompt_store.prompt_ids_of), so a run keeps a few numbers instead of one id per prompt.

The hourly clean-up keeps every revision a run points to and the newest KEEP_NEWEST of each item; the texts
of the others are then removed by prompt_store's clean-up once nothing else uses them.
"""

from collections import Counter

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from . import prompt_store
from .db import PromptSet, Revision, Run, SessionLocal, Suite, SystemPrompt, iso, now

KEEP_NEWEST = 10
DETAIL_PROMPTS = 50  # prompt texts added and removed shown in a revision's details, each way
DETAIL_CHARACTERS = 2000  # of each of them
SYSTEM_PROMPT_CHARACTERS = 20_000
MODELS = {"suite": Suite, "prompt_set": PromptSet, "system_prompt": SystemPrompt}
# Suite settings shown as prompt or system prompt changes, not as settings of their own.
TEXT_KEYS = {"prompt_ids", "prompt_count", "system_prompt_text_id", "system_prompt_length"}
FIELDS = ("name", "prompt_ids", "text_id", "data")  # what a revision keeps of its item
RUNS_SHOWN = 20  # newest runs listed per revision; the window says how many more used it


# ---- saving


def state_of(kind: str, item) -> dict:
    """The fields of a revision for the item as it is now."""
    if kind == "suite":
        config = {key: value for key, value in item.config.items() if key not in ("prompt_ids", "prompt_count")}
        return {
            "name": item.name,
            "prompt_ids": item.config.get("prompt_ids"),  # own prompts only; prompt sets have their own revisions
            "text_id": config.get("system_prompt_text_id"),
            "data": {"description": item.description, "config": config},
        }
    if kind == "prompt_set":
        return {
            "name": item.name,
            "prompt_ids": list(item.prompt_ids or []),
            "text_id": None,
            "data": {"description": item.description, "prompt_images": list(item.prompt_images or [])},
        }
    return {"name": item.name, "prompt_ids": None, "text_id": item.text_id, "data": {"description": item.description}}


def newest(db: Session, kind: str, item_id: int, below: int | None = None) -> Revision | None:
    """The item's newest revision (below: the newest one numbered lower)."""
    query = select(Revision).where(Revision.kind == kind, Revision.item_id == item_id)
    if below is not None:
        query = query.where(Revision.number < below)
    return db.scalars(query.order_by(Revision.number.desc()).limit(1)).first()


def current(db: Session, kind: str, item, by: str) -> Revision:
    """The item's newest revision, or a new one when the item changed since (a save that changes nothing adds
    none). Called by every save, and when a run is made, so a run always points to what it sent."""
    state = state_of(kind, item)
    last = newest(db, kind, item.id)
    if last and state == {field: getattr(last, field) for field in FIELDS}:
        return last
    if last:
        revision = Revision(kind=kind, item_id=item.id, number=last.number + 1, created_by=by, **state)
    else:  # an item from before revisions: its first one says who made it and when it was last saved
        made = {"created_by": item.created_by or by, "created_at": item.updated_at or now()}
        revision = Revision(kind=kind, item_id=item.id, number=1, **made, **state)
    db.add(revision)
    db.flush()
    return revision


def save_all(by: str) -> int:
    """At start-up: a revision for every item that changed without one (built-ins the app updated, settings an
    update changed, items from before revisions). Returns how many were added."""
    added = 0
    with SessionLocal() as db:
        for kind, model in MODELS.items():
            for item in db.scalars(select(model)):
                before = newest(db, kind, item.id)
                if current(db, kind, item, by) is not before:
                    added += 1
        db.commit()
    return added


def for_run(db: Session, suite: Suite, by: str) -> list[int]:
    """The revisions a run of this suite uses, in order: the suite's, each chosen prompt set's (in the suite's
    order), the saved system prompt's."""
    config = suite.config
    used = [current(db, "suite", suite, by)]
    if config.get("prompt_source") == "saved":
        wanted = config.get("prompt_set_ids") or []
        sets = {s.id: s for s in db.scalars(select(PromptSet).where(PromptSet.id.in_(wanted)))}
        used += [current(db, "prompt_set", sets[set_id], by) for set_id in wanted if set_id in sets]
    if config.get("system_prompt_source") == "saved":
        saved = db.get(SystemPrompt, config.get("system_prompt_id") or 0)
        if saved:
            used.append(current(db, "system_prompt", saved, by))
    return [revision.id for revision in used]


def forget_item(db: Session, kind: str, item_id: int) -> None:
    """When an item is deleted, its revisions lose the item: a new item may get the same id (SQLite gives out the
    id of the last row deleted again). Runs keep using theirs; the hourly clean-up removes the rest."""
    db.execute(update(Revision).where(Revision.kind == kind, Revision.item_id == item_id).values(item_id=None))


def used_by_runs(db: Session) -> set[int]:
    return {revision_id for ids in db.scalars(select(Run.config["revision_ids"])) for revision_id in ids or []}


# ---- the Revisions window


def listing(db: Session, kind: str, item_id: int) -> list[dict]:
    """The item's revisions, newest first, each with what changed since the one before and the runs that used it."""
    revisions = list(
        db.scalars(select(Revision).where(Revision.kind == kind, Revision.item_id == item_id).order_by(Revision.number))
    )
    runs = runs_by_revision(db, {revision.id for revision in revisions})
    sizes = prompt_store.sizes(db, [r.text_id for r in revisions if r.text_id])
    out = []
    for i, revision in enumerate(revisions):
        before = revisions[i - 1] if i else None
        out.append(
            {
                "id": revision.id,
                "number": revision.number,
                "name": revision.name,
                "created_by": revision.created_by,
                "created_at": iso(revision.created_at),
                "prompt_count": len(revision.prompt_ids or []),
                "changes": changes(before, revision, sizes) if before else [],
                "runs": runs.get(revision.id, [])[:RUNS_SHOWN],
                "run_count": len(runs.get(revision.id, [])),
            }
        )
    return out[::-1]


def of_item(db: Session, kind: str, item_id: int, number: int) -> Revision | None:
    query = select(Revision).where(Revision.kind == kind, Revision.item_id == item_id, Revision.number == number)
    return db.scalars(query).first()


def details(db: Session, revision: Revision) -> dict:
    """Everything that changed since the revision before (for the first one: everything it holds), with the
    full values: settings, the prompt texts added and removed (the first DETAIL_PROMPTS of each, each cut to
    DETAIL_CHARACTERS) and the system prompt texts (cut to SYSTEM_PROMPT_CHARACTERS)."""
    before = newest(db, revision.kind, revision.item_id, below=revision.number)
    old = before or Revision(name="", prompt_ids=None, text_id=None, data={})
    out = {
        "number": revision.number,
        "previous": before.number if before else None,
        "settings": setting_changes(old, revision),
    }
    old_ids, new_ids = old.prompt_ids or [], revision.prompt_ids or []
    if old_ids != new_ids:
        out["prompts"] = prompt_texts(db, old_ids, new_ids)
    if old.text_id != revision.text_id:
        out["system_prompt"] = {
            "before": prompt_store.text_of(db, old.text_id)[:SYSTEM_PROMPT_CHARACTERS],
            "after": prompt_store.text_of(db, revision.text_id)[:SYSTEM_PROMPT_CHARACTERS],
        }
    return out


def prompt_texts(db: Session, old: list[int], new: list[int]) -> dict:
    """The prompts added and removed (counting repeats), with the first texts of each."""
    added, removed = prompt_diff(old, new)

    def shown(ids: list[int]) -> list[str]:
        return [text[:DETAIL_CHARACTERS] for text in prompt_store.texts(db, ids[:DETAIL_PROMPTS])]

    return {
        "before": len(old),
        "after": len(new),
        "added": shown(added),
        "removed": shown(removed),
        "added_count": len(added),
        "removed_count": len(removed),
    }


def suite_config(revision: Revision) -> dict:
    """The suite settings a revision holds, as a suite keeps them (a copy of the revision)."""
    config = dict((revision.data or {}).get("config") or {})
    if revision.prompt_ids is not None:
        config["prompt_ids"], config["prompt_count"] = list(revision.prompt_ids), len(revision.prompt_ids)
    return config


def runs_by_revision(db: Session, wanted: set[int]) -> dict[int, list[dict]]:
    """revision id -> the runs that used it ({id, name}), newest first. Reads only the runs' pointers."""
    found: dict[int, list[dict]] = {}
    query = select(Run.id, Run.name, Run.config["revision_ids"]).order_by(Run.id.desc())
    for run_id, name, used in db.execute(query):
        for revision_id in set(used or []) & wanted:
            found.setdefault(revision_id, []).append({"id": run_id, "name": name})
    return found


def changes(before: Revision, after: Revision, sizes: dict[int, int]) -> list[dict]:
    """What changed between two revisions of one item: {field, before, after}; prompts with added / removed
    counts and the system prompt with its length come first, then setting_changes."""
    found = []
    if (before.prompt_ids or []) != (after.prompt_ids or []):
        found.append(prompt_change(before.prompt_ids or [], after.prompt_ids or []))
    if before.text_id != after.text_id:
        found.append(
            {"field": "system_prompt", "before": sizes.get(before.text_id, 0), "after": sizes.get(after.text_id, 0)}
        )
    return found + setting_changes(before, after)


def setting_changes(before: Revision, after: Revision) -> list[dict]:
    """Name, description, pictures and suite settings (by their key) that changed."""
    found = []
    if before.name != after.name:
        found.append({"field": "name", "before": before.name, "after": after.name})
    old, new = before.data or {}, after.data or {}
    if old.get("description") != new.get("description"):
        found.append({"field": "description", "before": old.get("description"), "after": new.get("description")})
    if old.get("prompt_images") != new.get("prompt_images"):
        found.append({"field": "pictures", "before": picture_count(old), "after": picture_count(new)})
    old_config, new_config = flat(old.get("config") or {}), flat(new.get("config") or {})
    for key in sorted((set(old_config) | set(new_config)) - TEXT_KEYS):
        if old_config.get(key) != new_config.get(key):
            found.append({"field": key, "before": old_config.get(key), "after": new_config.get(key)})
    return found


def flat(config: dict) -> dict:
    """Suite settings with the engine and server metrics options as their own keys ("guidellm.http2"), so a
    change shows the one option that changed. Extra request fields stay one value."""
    out = {}
    for key, value in config.items():
        if isinstance(value, dict) and key != "extra_body":
            out.update({f"{key}.{inner}": inner_value for inner, inner_value in value.items()})
        else:
            out[key] = value
    return out


def picture_count(data: dict) -> int:
    return sum(len(ids or []) for ids in data.get("prompt_images") or [])


def prompt_diff(old: list[int], new: list[int]) -> tuple[list[int], list[int]]:
    """The text ids added and removed, counting repeats."""
    return list((Counter(new) - Counter(old)).elements()), list((Counter(old) - Counter(new)).elements())


def prompt_change(old: list[int], new: list[int]) -> dict:
    """Prompts added and removed, and the count before and after."""
    added, removed = prompt_diff(old, new)
    return {"field": "prompts", "before": len(old), "after": len(new), "added": len(added), "removed": len(removed)}


# ---- clean-up


def remove_unused(db: Session) -> int:
    """Delete revisions no run points to, except the newest KEEP_NEWEST of each item that still exists. The caller
    commits; prompt_store.remove_unused runs after it, so their texts go too."""
    used = used_by_runs(db)
    existing = {kind: set(db.scalars(select(model.id))) for kind, model in MODELS.items()}
    kept_per_item: Counter = Counter()
    gone = []
    query = select(Revision.id, Revision.kind, Revision.item_id).order_by(Revision.number.desc())
    for revision_id, kind, item_id in db.execute(query):
        newest_of_item = item_id in existing.get(kind, ()) and kept_per_item[(kind, item_id)] < KEEP_NEWEST
        kept_per_item[(kind, item_id)] += 1
        if revision_id not in used and not newest_of_item:
            gone.append(revision_id)
    for part in prompt_store.in_parts(gone):
        db.execute(delete(Revision).where(Revision.id.in_(part)))
    return len(gone)
