"""Prompt texts and system prompt texts: stored once per content (compressed), shared by every prompt set,
system prompt, suite and run that uses them, and removed by the hourly clean-up once nothing uses them.

Who points to a text (`prompt_texts.id`):
- a prompt set: `prompt_ids`, one id per prompt, in sending order;
- a system prompt: `text_id`;
- a suite with its own prompts: `config["prompt_ids"]` and `config["system_prompt_text_id"]`;
- a revision (revisions.py): `prompt_ids` and `text_id`;
- a run: `config["system_prompt_text_id"]`, and its prompts through the revisions it used
  (`config["revision_ids"]`, see prompt_ids_of).

A revision never changes and a text that something points to is never removed, so a run keeps exactly the
texts it sent, as before when it kept a copy of them ("runs keep their own copy"). Editing a prompt set
stores only the prompts that changed; runs made before keep pointing to the old revision.

Texts are only read where they are really needed (a job for the agent, prompt files and downloads, a
suite's own prompts in its window). Lists, Compare and the run page use `config["prompt_count"]`.
"""

import hashlib
import json
import zlib
from collections.abc import Iterable, Iterator

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import PromptSet, PromptText, Revision, Run, Suite, SystemPrompt

IDS_PER_QUERY = 500  # well under SQLite's limit of bound values; keeps each query small


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def pack(text: str) -> bytes:
    return zlib.compress(text.encode("utf-8"), 6)


def unpack(data: bytes) -> str:
    return zlib.decompress(data).decode("utf-8")


def in_parts(values: Iterable, size: int = IDS_PER_QUERY) -> Iterator[list]:
    values = list(values)
    for start in range(0, len(values), size):
        yield values[start : start + size]


# ---- store and read


def ids_by_digest(db: Session, digests: Iterable[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    for part in in_parts(set(digests)):
        found.update(db.execute(select(PromptText.sha256, PromptText.id).where(PromptText.sha256.in_(part))).all())
    return found


def store(db: Session, texts: list[str]) -> list[int]:
    """The id of each text, in the same order; texts not stored before are added (the caller commits)."""
    digests = [digest(text) for text in texts]
    known = ids_by_digest(db, digests)
    new = {}
    for text, text_digest in zip(texts, digests, strict=True):
        if text_digest not in known and text_digest not in new:
            new[text_digest] = PromptText(sha256=text_digest, size=len(text), data=pack(text))
    if new:
        try:
            with db.begin_nested():
                db.add_all(new.values())
        except IntegrityError:
            # The same new text was stored at the same moment by another request: use that one.
            return store(db, texts)
        known.update({text_digest: row.id for text_digest, row in new.items()})
    return [known[text_digest] for text_digest in digests]


def store_one(db: Session, text: str) -> int | None:
    """The id of one text; None for no text."""
    return store(db, [text])[0] if text else None


def texts(db: Session, ids: list[int]) -> list[str]:
    """The texts of these ids, in the same order (an id may come several times)."""
    found: dict[int, str] = {}
    for part in in_parts(set(ids)):
        found.update((row_id, unpack(data)) for row_id, data in db.execute(rows_with_data(part)).all())
    missing = sorted(set(ids) - set(found))
    if missing:
        raise LookupError(f"Prompt text(s) {missing[:5]} are missing from the database")
    return [found[text_id] for text_id in ids]


def text_of(db: Session, text_id: int | None) -> str:
    return texts(db, [text_id])[0] if text_id else ""


def rows_with_data(ids: list[int]):
    return select(PromptText.id, PromptText.data).where(PromptText.id.in_(ids))


def sizes(db: Session, ids: Iterable[int]) -> dict[int, int]:
    """id -> characters, without reading the texts."""
    found: dict[int, int] = {}
    for part in in_parts(set(ids)):
        found.update(db.execute(select(PromptText.id, PromptText.size).where(PromptText.id.in_(part))).all())
    return found


# ---- settings of suites and runs


def stored_config(db: Session, config: dict) -> dict:
    """A suite's or run's settings as they are saved: the texts (`prompts`, `system_prompt`) become ids,
    with their count and length kept next to them, so nothing needs the texts to count them."""
    out = {key: value for key, value in config.items() if key not in ("prompts", "system_prompt")}
    if "prompts" in config:
        out["prompt_ids"] = store(db, list(config["prompts"] or []))
    if "prompt_ids" in out:
        out["prompt_count"] = len(out["prompt_ids"])
    if "system_prompt" in config:
        text = config["system_prompt"] or ""
        out["system_prompt_text_id"] = store_one(db, text)
        out["system_prompt_length"] = len(text)
    return out


def prompt_ids_of(db: Session, config: dict) -> list[int]:
    """The text ids of the prompts saved settings send, in order: a suite's own, or a run's from the revisions it
    used (their prompt ids joined in the run's order)."""
    if "revision_ids" not in config:
        return list(config.get("prompt_ids") or [])
    wanted = config["revision_ids"] or []
    found = dict(db.execute(select(Revision.id, Revision.prompt_ids).where(Revision.id.in_(wanted))).all())
    return [text_id for revision_id in wanted for text_id in found.get(revision_id) or []]


def full_config(db: Session, config: dict) -> dict:
    """Saved settings with the texts filled in again (`prompts`, `system_prompt`), as engines use them."""
    return {
        **config,
        "prompts": texts(db, prompt_ids_of(db, config)),
        "system_prompt": text_of(db, config.get("system_prompt_text_id")),
    }


def page_config(db: Session, config: dict, characters: int = 2000) -> dict:
    """Saved settings for the run page: no prompts (the Prompts box loads its first ones when opened) and the
    start of the system prompt."""
    shown = {key: value for key, value in config.items() if key != "prompt_ids"}
    system_prompt = text_of(db, config.get("system_prompt_text_id"))
    return {**shown, "prompts": [], "system_prompt": system_prompt[:characters]}


def first_texts(db: Session, config: dict, prompts: int = 20, characters: int = 10_000) -> list[str]:
    """The first prompts of saved settings, at most `characters` together (the run page's Prompts box)."""
    first, left = [], characters
    for text in texts(db, prompt_ids_of(db, config)[:prompts]):
        if left <= 0:
            break
        first.append(text[:left])
        left -= len(text)
    return first


def list_key(db: Session, config: dict) -> str:
    """A short fingerprint of the prompts saved settings send, in order: the same for the same prompts (Compare
    warns when runs sent different ones without loading the texts)."""
    return hashlib.sha256(json.dumps(prompt_ids_of(db, config)).encode()).hexdigest()[:16]


def count(config: dict) -> int:
    """How many prompts saved settings have (also filled-in ones, and settings from before the count)."""
    return config["prompt_count"] if "prompt_count" in config else len(config.get("prompts") or [])


def system_prompt_length(config: dict) -> int:
    return config.get("system_prompt_length", len(config.get("system_prompt") or ""))


# ---- clean-up


def ids_in(value) -> set[int]:
    """Text ids in a saved list or single id (old or broken values count as none)."""
    if isinstance(value, int):
        return {value}
    if isinstance(value, list):
        return {item for item in value if isinstance(item, int)}
    return set()


def used_ids(db: Session) -> set[int]:
    """Texts that a prompt set, system prompt, suite, revision or run still points to. Only the id lists are read,
    never whole settings."""
    used: set[int] = set()
    for prompt_ids in db.scalars(select(PromptSet.prompt_ids)):
        used |= ids_in(prompt_ids)
    for text_id in db.scalars(select(SystemPrompt.text_id)):
        used |= ids_in(text_id)
    for table in (Suite, Run):  # runs: prompt_ids only until they are moved to revisions (0.3.6 update)
        for prompt_ids, system_id in db.execute(
            select(table.config["prompt_ids"], table.config["system_prompt_text_id"])
        ):
            used |= ids_in(prompt_ids) | ids_in(system_id)
    for prompt_ids, text_id in db.execute(select(Revision.prompt_ids, Revision.text_id)):
        used |= ids_in(prompt_ids) | ids_in(text_id)
    return used


# Texts found unused by the last clean-up. A text is deleted only when two clean-ups in a row (an hour apart)
# find it unused: a prompt set being saved at that moment may just have picked an unused text again
# (store finds it by content) and not committed yet.
unused_last_time: set[int] = set()


def remove_unused(db: Session) -> int:
    """Delete the texts nothing has pointed to for a whole clean-up interval (the hourly clean-up). Returns
    how many; the caller commits."""
    global unused_last_time
    unused = set(db.scalars(select(PromptText.id))) - used_ids(db)
    gone = sorted(unused & unused_last_time)
    unused_last_time = unused - set(gone)
    for part in in_parts(gone):
        db.query(PromptText).filter(PromptText.id.in_(part)).delete(synchronize_session=False)
    return len(gone)
