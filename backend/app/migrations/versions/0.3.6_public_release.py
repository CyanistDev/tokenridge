"""Public release 0.3.6: every database update since 0.3.1, in one step.

1. Single saved prompts of versions before 0.1.10 (table `prompts`) become prompt sets of one prompt, and
   suites that ticked them tick those sets, as the start-up step did until now. The table is then dropped.
2. Prompt texts are stored once (prompt_store.py): every prompt text and system prompt text moves into
   `prompt_texts` (one row per content, zlib-compressed; the table is new and made by create_all before
   this runs), and prompt sets, system prompts, suites and runs keep ids instead:
   - prompt sets: `prompts` (texts) -> `prompt_ids`;
   - system prompts: `text` -> `text_id`;
   - suites and runs: `config.prompts` -> `config.prompt_ids` + `prompt_count`, `config.system_prompt` ->
     `config.system_prompt_text_id` + `system_prompt_length`. Suites that use prompt sets or a saved system
     prompt keep no texts at all (the run takes them from the sets, as before).
   Runs are done a few at a time, so a large database does not need much memory.
3. Revisions (revisions.py; the table is new, made by create_all): each run's prompts become one revision of
   kind "prompts" per distinct list (shared by runs that sent the same prompts); the run keeps
   `config.revision_ids` instead of `config.prompt_ids`. Revision 1 of each suite, prompt set and system
   prompt is made at start-up (revisions.save_all).

After the update, start-up switches a SQLite file to giving deleted space back (db.reclaim_space_setup).

Safe on any database: each step only changes what is still in the old form. A new database is made
complete by create_all and only marked as this version (see db.upgrade_schema). Later changes before the
0.3.6 release are added here as more steps.

Revision ID: 0.3.6
Revises: 0.3.1
Created: 2026-12-27
"""

import hashlib
import json
import zlib
from datetime import datetime

from alembic import op
from sqlalchemy import JSON, bindparam, inspect, text

revision = "0.3.6"
down_revision = "0.3.1"
branch_labels = None
depends_on = None

RUNS_AT_A_TIME = 20  # a run's settings can hold 20 MB of prompts


def upgrade() -> None:
    conn = op.get_bind()
    single_prompts_to_sets(conn)
    prompt_set_texts(conn)
    system_prompt_texts(conn)
    suite_texts(conn)
    run_texts(conn)
    run_revisions(conn)


# ---- texts, as prompt_store.py stores them (copied, so this step never changes)


def store(conn, texts: list[str], known: dict[str, int]) -> list[int]:
    """The id of each text; new ones are added. known: digest -> id, kept between calls."""
    ids = []
    for value in texts:
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
        if digest not in known:
            found = conn.execute(text("SELECT id FROM prompt_texts WHERE sha256 = :d"), {"d": digest}).scalar()
            if found is None:
                conn.execute(
                    text("INSERT INTO prompt_texts (sha256, size, data) VALUES (:d, :s, :b)"),
                    {"d": digest, "s": len(value), "b": zlib.compress(value.encode("utf-8"), 6)},
                )
                found = conn.execute(text("SELECT id FROM prompt_texts WHERE sha256 = :d"), {"d": digest}).scalar()
            known[digest] = found
        ids.append(known[digest])
    return ids


def store_one(conn, value: str, known: dict[str, int]) -> int | None:
    return store(conn, [value], known)[0] if value else None


def loaded(value):
    """JSON as the driver gives it: text on SQLite, already read on PostgreSQL."""
    return json.loads(value) if isinstance(value, str) else value


def columns_of(conn, table: str) -> set[str]:
    return {column["name"] for column in inspect(conn).get_columns(table)}


# ---- 1. single prompts of versions before 0.1.10


def single_prompts_to_sets(conn) -> None:
    if "prompts" not in inspect(conn).get_table_names():
        return
    has_locked = {"locked", "source"} <= columns_of(conn, "prompts")
    extra = ", locked, source" if has_locked else ""
    rows = conn.execute(
        text(f"SELECT id, name, text, description, created_by, created_at{extra} FROM prompts ORDER BY id")
    ).all()
    if rows:
        new_set_id = sets_for_single_prompts(conn, rows, has_locked)
        tick_sets_in_suites(conn, new_set_id)
    conn.execute(text("DROP TABLE prompts"))


def sets_for_single_prompts(conn, rows, has_locked: bool) -> dict[int, int]:
    """Each prompt as a set of its own (texts still in the old column: step 2 moves them). Built-in single
    prompts of an unreleased test build map to the built-in set of the same benchmark."""
    sets_by_name = dict(conn.execute(text("SELECT name, id FROM prompt_sets")).all())
    locked_sets = set(conn.execute(text("SELECT id FROM prompt_sets WHERE locked")).scalars())
    new_set_id = {}
    for row in rows:
        if has_locked and row.locked:
            if row.source in sets_by_name:
                new_set_id[row.id] = sets_by_name[row.source]
            continue
        set_id = sets_by_name.get(row.name)
        if set_id is None or set_id in locked_sets:
            name = (row.name if set_id is None else f"{row.name} (saved prompt)")[:120]
            created = row.created_at
            if isinstance(created, str):
                created = datetime.fromisoformat(created)
            conn.execute(
                text(
                    "INSERT INTO prompt_sets (name, description, prompts, prompt_images, source, locked,"
                    " created_by, created_at, updated_at)"
                    " VALUES (:n, :d, :value, '[]', '', :f, :b, :c, :c)"
                ).bindparams(bindparam("value", type_=JSON)),
                {
                    "n": name,
                    "d": row.description or "",
                    "value": [row.text],
                    "f": False,
                    "b": row.created_by or "",
                    "c": created or datetime.now(),
                },
            )
            set_id = conn.execute(text("SELECT id FROM prompt_sets WHERE name = :n"), {"n": name}).scalar()
            sets_by_name[name] = set_id
        new_set_id[row.id] = set_id
    return new_set_id


def tick_sets_in_suites(conn, new_set_id: dict[int, int]) -> None:
    for suite_id, raw in conn.execute(text("SELECT id, config FROM suites")).all():
        config = loaded(raw)
        if config.get("prompt_ids") and not config.get("prompt_set_ids"):
            ids = [new_set_id[i] for i in config.pop("prompt_ids") if i in new_set_id]
            config["prompt_set_ids"] = list(dict.fromkeys(ids))  # keep order, drop repeats
            save_config(conn, "suites", suite_id, config)


# ---- 2. texts stored once


def prompt_set_texts(conn) -> None:
    have = columns_of(conn, "prompt_sets")
    if "prompts" not in have:
        return  # done before
    if "prompt_ids" not in have:
        conn.execute(text("ALTER TABLE prompt_sets ADD COLUMN prompt_ids JSON NOT NULL DEFAULT '[]'"))
    known: dict[str, int] = {}
    for set_id in list(conn.execute(text("SELECT id FROM prompt_sets")).scalars()):
        raw = conn.execute(text("SELECT prompts FROM prompt_sets WHERE id = :i"), {"i": set_id}).scalar()
        ids = store(conn, list(loaded(raw) or []), known)
        conn.execute(as_json("UPDATE prompt_sets SET prompt_ids = :value WHERE id = :i"), {"value": ids, "i": set_id})
    conn.execute(text("ALTER TABLE prompt_sets DROP COLUMN prompts"))
    if conn.dialect.name != "sqlite":
        conn.execute(text("ALTER TABLE prompt_sets ALTER COLUMN prompt_ids DROP DEFAULT"))


def system_prompt_texts(conn) -> None:
    have = columns_of(conn, "system_prompts")
    if "text" not in have:
        return
    if "text_id" not in have:
        conn.execute(text("ALTER TABLE system_prompts ADD COLUMN text_id INTEGER"))
    known: dict[str, int] = {}
    for prompt_id, value in conn.execute(text("SELECT id, text FROM system_prompts")).all():
        conn.execute(
            text("UPDATE system_prompts SET text_id = :t WHERE id = :i"),
            {"t": store_one(conn, value or "", known), "i": prompt_id},
        )
    conn.execute(text("ALTER TABLE system_prompts DROP COLUMN text"))


def stored_config(conn, config: dict, keeps_texts: bool, keeps_system_prompt: bool, known: dict) -> dict:
    """config with its texts replaced by ids (as prompt_store.stored_config). keeps_texts / keeps_system_prompt
    False: the texts are not kept at all (they come from prompt sets or a saved system prompt)."""
    prompts = config.pop("prompts", None)
    if keeps_texts and prompts is not None:
        config["prompt_ids"] = store(conn, list(prompts or []), known)
        config["prompt_count"] = len(config["prompt_ids"])
    system_prompt = config.pop("system_prompt", None)
    if keeps_system_prompt and system_prompt is not None:
        config["system_prompt_text_id"] = store_one(conn, system_prompt or "", known)
        config["system_prompt_length"] = len(system_prompt or "")
    return config


def as_json(sql: str):
    """A statement whose :value is written as JSON, the same way on SQLite and PostgreSQL."""
    return text(sql).bindparams(bindparam("value", type_=JSON))


def save_config(conn, table: str, row_id: int, config: dict) -> None:
    conn.execute(as_json(f"UPDATE {table} SET config = :value WHERE id = :i"), {"value": config, "i": row_id})


def suite_texts(conn) -> None:
    known: dict[str, int] = {}
    for suite_id in list(conn.execute(text("SELECT id FROM suites")).scalars()):
        config = loaded(conn.execute(text("SELECT config FROM suites WHERE id = :i"), {"i": suite_id}).scalar())
        if "prompts" not in config and "system_prompt" not in config:
            continue
        own_prompts = config.get("prompt_source") != "saved"
        own_system_prompt = config.get("system_prompt_source") != "saved"
        save_config(conn, "suites", suite_id, stored_config(conn, config, own_prompts, own_system_prompt, known))


def run_texts(conn) -> None:
    known: dict[str, int] = {}
    run_ids = list(conn.execute(text("SELECT id FROM runs ORDER BY id")).scalars())
    for start in range(0, len(run_ids), RUNS_AT_A_TIME):
        part = run_ids[start : start + RUNS_AT_A_TIME]
        marks = ", ".join(str(int(run_id)) for run_id in part)
        for run_id, raw in conn.execute(text(f"SELECT id, config FROM runs WHERE id IN ({marks})")).all():
            config = loaded(raw)
            if "prompts" in config or "system_prompt" in config:
                save_config(conn, "runs", run_id, stored_config(conn, config, True, True, known))


# ---- 3. revisions


def add_revision(conn, kind: str, item_id, row: dict) -> int:
    """Insert a revision with number 1 and return its id."""
    statement = text(
        "INSERT INTO revisions (kind, item_id, number, name, created_by, created_at, prompt_ids, text_id, data)"
        " VALUES (:k, :i, 1, :n, :b, :c, :p, :t, :d) RETURNING id"
    ).bindparams(bindparam("p", type_=JSON), bindparam("d", type_=JSON))
    values = {"k": kind, "i": item_id, "n": row["name"], "b": row["by"], "c": row["at"] or datetime.now()}
    return conn.execute(statement, {**values, "p": row["prompt_ids"], "t": row["text_id"], "d": row["data"]}).scalar()


def run_revisions(conn) -> None:
    """Each run's prompt ids move into a "prompts" revision, one per distinct list; the run points to it."""
    by_digest: dict[str, int] = {}
    run_ids = list(conn.execute(text("SELECT id FROM runs ORDER BY id")).scalars())
    for start in range(0, len(run_ids), RUNS_AT_A_TIME):
        marks = ", ".join(str(int(run_id)) for run_id in run_ids[start : start + RUNS_AT_A_TIME])
        for run_id, raw, by, at in conn.execute(
            text(f"SELECT id, config, created_by, created_at FROM runs WHERE id IN ({marks})")
        ).all():
            config = loaded(raw)
            if "prompt_ids" not in config:
                continue
            ids = list(config.pop("prompt_ids") or [])
            digest = hashlib.sha256(json.dumps(ids).encode()).hexdigest()
            if digest not in by_digest:
                row = {"name": "", "by": by, "at": at, "prompt_ids": ids, "text_id": None, "data": {}}
                by_digest[digest] = add_revision(conn, "prompts", None, row)
            config["revision_ids"] = [by_digest[digest]]
            save_config(conn, "runs", run_id, config)


def downgrade() -> None:
    raise NotImplementedError("A database is never moved back to an older version")
