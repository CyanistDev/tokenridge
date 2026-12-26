"""Benchmark engines: the tools that generate load and measure it.

  guidellm - GuideLLM, the vLLM project's benchmark tool
  aiperf   - NVIDIA AIPerf (successor of GenAI-Perf)

The external tools are used as they ship: the app starts their command line once
per stage (one repetition at one concurrency level), waits, and reads the report
file they write. Each adapter below then copies the tool's own numbers into ONE
common format, so the rest of the app (storage, charts, PDF, CSV) never needs to
know which engine produced a run.

Common stage metrics (flat dict):
  requests, ok, errors, error_rate, duration_s,
  requests_per_s, output_tokens_per_s, total_tokens_per_s, prompt_tokens, completion_tokens,
  <name>_mean/_min/_p50/_p90/_p95/_p99/_max for name in
      ttft_ms, latency_ms, itl_ms, req_tokens_per_s
Common request row: see EMPTY_ROW below (same keys).

A `config: dict` below is a suite config as a run stores it; its fields and defaults are
described once, typed, in api.SuiteConfig.
"""

import asyncio
import contextlib
import hashlib
import io
import json
import os
import random
import shlex
import shutil
import tempfile
import time
import urllib.parse
import zipfile
from collections.abc import Iterator
from importlib import metadata
from pathlib import Path

import certifi

from . import stats, tool_process

ENGINE_LABELS = {"guidellm": "GuideLLM", "aiperf": "NVIDIA AIPerf"}
PICTURE_EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
# GuideLLM 0.8.1 reads one picture per row of a data file (one picture column, no lists), but it reads
# several data files side by side, row by row: picture 1 goes in prompts.jsonl, pictures 2-4 of the
# same row in pictures-2.jsonl ... pictures-4.jsonl (an empty row sends none).
GUIDELLM_MORE_PICTURES = "more_pictures"  # pictures 2-4 of a row, moved to their own files before GuideLLM reads it
COPY_RETRIES = 100  # a copy that matches an earlier one gets up to this many more pixels changed
# "Make each picture unique": the copies of one stage together may not be bigger than this (the agent's
# /tmp can be in memory, as in the secure setup).
UNIQUE_PICTURES_MAX_BYTES = 1024**3
# The agent's disk folder for run and stage files (prompt files, picture copies, the engines' copies
# of them). /tmp can be in memory, where those files count against the agent's memory limit.
WORK_DIR_ENV = "TOKENRIDGE_WORK_DIR"
# Runs made by older versions may have used the app's own generator, which was removed.
RETIRED_LABELS = {"builtin": "Built-in (retired)"}


def engine_label(config: dict | None) -> str:
    """The engine's name from a run's settings: there from the start, also when a run failed or was cancelled."""
    engine = (config or {}).get("engine")
    return ENGINE_LABELS.get(engine) or RETIRED_LABELS.get(engine, "Built-in (retired)")


STAT_NAMES = ("mean", "min", "p50", "p90", "p95", "p99", "max")
# Rows written to the prompt file when a stage runs for a fixed time instead of a fixed count.
DURATION_MODE_ROWS = 20000
# Tagged prompts in "fixed time" mode: enough rows for the suite's requests per stream per second
# (tags_per_stream_second, default 2) at the highest level, at least TAGGED_DURATION_MIN_ROWS, at
# most TAGGED_MAX_ROWS (and about 200 MB of text, system prompt included).
TAGGED_DURATION_MIN_ROWS = 1000  # owner, 2026-12-05 (was 5000): smaller files for slow models
TAGGED_MAX_ROWS = 200_000
TAGGED_MAX_CHARS = 200_000_000
TAG_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
# Show command shows this instead of real tags: the real ones are new for every repetition and
# are never saved.
TAG_PLACEHOLDER = "xxxxxx"
# Show command shows at most this many lines of a prompt file.
PREVIEW_LINES = 50
# Show command never shows (or lets you copy) a huge text: a long line is cut after
# PREVIEW_LINE_CHARS characters and the preview stops after PREVIEW_CHARS. Download has it all.
PREVIEW_LINE_CHARS = 1_000
PREVIEW_CHARS = 20_000
EMPTY_ROW = {
    "ok": False,
    "status_code": None,
    "error": "",
    "offset_s": 0.0,
    "ttft_ms": None,
    "latency_ms": None,
    "itl_ms": None,
    "tokens_per_s": None,
    "prompt_tokens": None,
    "completion_tokens": None,
}


# ------------------------------------------------------------------ engine versions and connection


def engine_version(engine: str) -> str:
    """The installed version (in the agent image), else the version the images were built for
    (the app image has no engines: GUIDELLM_VERSION / AIPERF_VERSION from the build)."""
    try:
        return metadata.version(engine)
    except metadata.PackageNotFoundError:
        return os.getenv(f"{engine.upper()}_VERSION", "").strip() or "not installed"


def split_base_url(base_url: str) -> tuple[str, str]:
    """'http://host:8000/v1' -> ('http://host:8000', '/v1'). Both tools want the server root."""
    base_url = base_url.rstrip("/")
    if base_url.endswith("/v1"):
        return base_url[:-3], "/v1"
    return base_url, ""


def write_ca_bundle(folder: Path, extra_pems: list[str], certs_dir: Path) -> str:
    """Public CAs + the app's trusted CAs in one file, handed to the tools as SSL_CERT_FILE."""
    parts = [Path(certifi.where()).read_text()]
    if certs_dir.is_dir():
        parts += [f.read_text() for f in sorted(certs_dir.iterdir()) if f.suffix.lower() in (".pem", ".crt", ".cer")]
    parts += extra_pems
    bundle = folder / "ca-bundle.pem"
    bundle.write_text("\n".join(parts))
    return str(bundle)


# ------------------------------------------------------------------ tags and requests per level


def make_tag(rng: random.Random) -> str:
    """6 random letters and digits, e.g. "k3f9a2"."""
    return "".join(rng.choices(TAG_ALPHABET, k=6))


def tag_prompt(tag: str, prompt: str) -> str:
    """The tag goes first in the user's message (after any system prompt), then a line break."""
    return f"[{tag}]\n{prompt}"


def requests_for_level(config: dict, concurrency: int) -> int:
    """ "A fixed number of requests" at one level: the typed number (Custom), or the concurrency
    multiplier: factor x this level, at least the suite's Min (default: the number of prompts,
    so every prompt is sent), at most 100,000.
    Example: x2 with Min 100 -> level 2 sends 100 (4 raised to 100), level 500 sends 1,000."""
    factor = config.get("requests_factor")
    if factor is None:
        return config["requests_per_level"]
    minimum = config.get("requests_min") or len(config["prompts"])
    return min(100_000, max(minimum, round(factor * concurrency), 1))


# ---- "KV cache filling" load type
#
# Each "level" of this type is a count of unique prompts (e.g. 10, 20, 50, 100, 1000), not a
# concurrency. The selected prompts are repeated (going round the list) until there are that many,
# each gets its own tag, and the same tagged file is sent once per repetition. Repetition 1 fills
# the prefix cache (cold); later repetitions show whether the cache still held them (warm).

KV_CACHE = "kv_cache"


def is_cache_test(config: dict) -> bool:
    """True for a suite with Load type "KV cache filling"."""
    return config.get("load_type") == KV_CACHE


def stage_levels(config: dict) -> list[int]:
    """The levels a run goes through: unique prompt counts (KV cache filling) or concurrencies."""
    return list(config["cache_counts"]) if is_cache_test(config) else list(config["concurrency_levels"])


def stage_plan(config: dict) -> list[tuple[int, int]]:
    """(repetition, level) of every stage, in run order.
    Concurrency: repetition 1 over all levels, then repetition 2 ...
    KV cache filling: one count with all its repetitions, then the next count, so a big count
    never pushes a small one out of the cache before it is measured again."""
    reps = range(1, config["repetitions"] + 1)
    if is_cache_test(config):
        return [(rep, count) for count in config["cache_counts"] for rep in reps]
    return [(rep, level) for rep in reps for level in config["concurrency_levels"]]


def stage_concurrency(config: dict, level: int) -> int:
    """Concurrent requests of a stage: the level itself, or the one fixed concurrency of a cache test."""
    return config.get("cache_concurrency", 1) if is_cache_test(config) else level


def cache_stage_config(config: dict, count: int) -> dict:
    """The settings one count of a cache test runs with: the prompts repeated up to `count`,
    each prompt once, always tagged."""
    prompts, pictures = config["prompts"], config.get("prompt_images")
    repeated = [prompts[i % len(prompts)] for i in range(count)]
    if sum(len(p) for p in repeated) > TAGGED_MAX_CHARS:
        raise ValueError(
            f"{count:,} unique prompts are too long together (over {TAGGED_MAX_CHARS:,} characters); "
            "use a smaller count or shorter prompts"
        )
    return {
        **config,
        "prompts": repeated,
        **({"prompt_images": [pictures[i % len(prompts)] for i in range(count)]} if pictures else {}),
        "load_mode": "prompts",
        "unique_prompts": True,
        "tags_per_level": False,
        "concurrency_levels": [stage_concurrency(config, count)],
    }


# ---- Tags and order of one stage, made from a seed
#
# A run draws one random seed when it starts (kept in memory, never saved). The tags and the
# prompt order of every stage are made from that seed, the repetition and the level:
# - tags: one list per repetition, or per level and repetition when "Each level
#   has different tags" is on (so the levels of a repetition share their tags when it is off);
# - order ("Randomized prompt order"): a new order for every level of every repetition.
# Show command's Download uses the same functions with a seed made from the suite settings, so
# the same settings, level and repetition always give the same file ("random but deterministic").


def tag_seed(config: dict, seed: int, repetition: int, concurrency: int | None) -> str:
    """Seed of the tags of one stage (the same for all levels of a repetition unless tags_per_level).
    KV cache filling: one list per count, the same for all its repetitions (concurrency = the count)."""
    if is_cache_test(config):
        return f"{seed}:tags:count:{concurrency}"
    return f"{seed}:tags:{repetition}" + (f":{concurrency}" if config.get("tags_per_level") else "")


def order_seed(seed: int, repetition: int, concurrency: int | None) -> str:
    """Seed of the prompt order of one stage (new for every level and repetition)."""
    return f"{seed}:order:{repetition}:{concurrency}"


def download_seed(config: dict) -> int:
    """Seed for Show command's Download: made from the suite settings, so the file is random but the
    same every time for the same settings, level and repetition."""
    digest = hashlib.sha256(json.dumps(config, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return int(digest[:15], 16)


def tagged_row_count(config: dict) -> int:
    """How many tagged prompts one stage needs, so no request repeats another inside a stage."""
    prompts = config["prompts"]
    if config["load_mode"] == "prompts":
        return len(prompts)
    if config["load_mode"] == "requests":
        return requests_for_level(config, max(config["concurrency_levels"]))  # the biggest level
    # Characters per line: the prompt and the system prompt every line repeats (left out of the cap
    # until 2026-12-25: 1 GB files ran agents out of memory).
    system = len(config["system_prompt"]) if sends_system_prompt(config) else 0
    average = max(1, sum(len(p) for p in prompts) // len(prompts) + system)
    if config["load_mode"] == "per_stream":
        # Each prompt x concurrency: enough for the highest level; lower levels use the first rows.
        wanted = len(prompts) * max(config["concurrency_levels"])
        return max(len(prompts), min(wanted, TAGGED_MAX_ROWS, TAGGED_MAX_CHARS // average))
    per_second = config.get("tags_per_stream_second", 2.0)
    wanted = max(
        TAGGED_DURATION_MIN_ROWS, round(per_second * max(config["concurrency_levels"]) * config["duration_seconds"])
    )
    return max(len(prompts), min(wanted, TAGGED_MAX_ROWS, TAGGED_MAX_CHARS // average))


def stage_tags(config: dict, rng: random.Random | None = None) -> list[str] | None:
    """The tags of one stage, one per row of the prompt file: row i is tags[i] + the prompt at i
    (going round the prompt list). Only the tags are kept (6 letters each), never tagged copies of the
    prompts: the file's lines are made one at a time when it is written. None when the suite's
    "Avoid prefix-cache hits" switch is off: then the prompt files stay as they were."""
    if not config.get("unique_prompts"):
        return None
    rng = rng or random.Random()
    tags, seen = [], set()
    for _ in range(tagged_row_count(config)):
        tag = make_tag(rng)
        while tag in seen:  # 2 billion possible tags, but make sure
            tag = make_tag(rng)
        seen.add(tag)
        tags.append(tag)
    return tags


def stage_order(total: int, block: int, rng: random.Random) -> list[int]:
    """Row order of one stage with "Randomized prompt order for each level and repetition".

    The rows go round the prompt list, so every `block` rows (one per prompt) hold each prompt once.
    Each block is shuffled on its own: the order is random, but the first rows of the file still
    hold every prompt equally often (a lower level that uses only the first rows stays fair).
    Example with 3 prompts and 6 rows: [2, 0, 1, 4, 5, 3]."""
    order = []
    for start in range(0, total, block):
        part = list(range(start, min(start + block, total)))
        rng.shuffle(part)
        order += part
    return order


def duration_end(config: dict) -> str:
    """Fixed time, when the time is up: "finish" or "cancel". GuideLLM can only cancel."""
    return "cancel" if config["engine"] == "guidellm" else config.get("duration_end", "finish")


def stage_request_count(config: dict, concurrency: int) -> int:
    """Requests per stage: one per prompt ("prompts"), every prompt once per concurrent
    request ("per_stream": prompts x concurrency) or the suite's fixed number."""
    if config["load_mode"] == "prompts":
        return len(config["prompts"])
    if config["load_mode"] == "per_stream":
        return len(config["prompts"]) * concurrency
    return requests_for_level(config, concurrency)


def stage_prompt_rows(config: dict, concurrency: int) -> int:
    """Rows of GuideLLM's prompt file without tags (it stops at the end of the file)."""
    if config["load_mode"] == "duration":
        return DURATION_MODE_ROWS
    return stage_request_count(config, concurrency)


# ------------------------------------------------------------------ prompt files


def sends_system_prompt(config: dict) -> bool:
    return bool(config["system_prompt"]) and config["api_mode"] == "chat"


def guidellm_row(config: dict, text: str, pictures: list[str] = ()) -> str:
    """One line of GuideLLM's prompts.jsonl: the system prompt goes in front of the (tagged) prompt,
    untagged, so the server can cache it. Pictures: the first in "image", the others for their own
    files (split_guidellm_line)."""
    row = {"prompt": text}
    if sends_system_prompt(config):
        row["system_prompt"] = config["system_prompt"]
    if pictures:
        row["image"] = pictures[0]
    if len(pictures) > 1:
        row[GUIDELLM_MORE_PICTURES] = list(pictures[1:])
    return json.dumps(row)


def guidellm_picture_file_count(config: dict) -> int:
    """How many pictures-N.jsonl files GuideLLM gets next to prompts.jsonl (most pictures on a prompt - 1)."""
    most = max((len(ids or []) for ids in config.get("prompt_images") or []), default=0)
    return max(0, most - 1)


def split_guidellm_line(line: str, count: int) -> list[str]:
    """One row of GuideLLM's files: [its prompts.jsonl line, its line of pictures-2.jsonl, ...]. With no
    extra picture files (count 0) the line stays as it is."""
    if not count:
        return [line]
    row = json.loads(line)
    more = row.pop(GUIDELLM_MORE_PICTURES, [])
    return [json.dumps(row)] + [
        json.dumps({"image": more[place] if place < len(more) else None}) for place in range(count)
    ]


def aiperf_row(config: dict, text: str, pictures: list[str] = ()) -> str:
    """One line of AIPerf's prompts.jsonl. With a system prompt it is a one-question conversation whose
    first turn is the system prompt (AIPerf's multi_turn format sends it as the system message of the
    request, untagged, like GuideLLM's system_prompt field); without one, its single_turn format.
    Pictures: the files in "images", next to the text."""
    turn = {"text": text, **({"images": list(pictures)} if pictures else {})}
    if sends_system_prompt(config):
        return json.dumps({"turns": [{"role": "system", "text": config["system_prompt"]}, turn]})
    return json.dumps(turn)


def row_pictures(config: dict, row: int) -> list[int]:
    """The picture ids of one row of a prompt file (rows go round the prompt list)."""
    pictures = config.get("prompt_images")
    return list(pictures[row % len(config["prompts"])] or []) if pictures else []


def picture_placeholder(row: int, picture_ids: list[int]) -> list[str]:
    """Picture names for Show command (the agent writes the real files)."""
    return [f"picture-{picture_id}" for picture_id in picture_ids]


def aiperf_dataset_type(config: dict) -> str:
    return "multi_turn" if sends_system_prompt(config) else "single_turn"


def prompt_file_lines(
    engine: str,
    config: dict,
    concurrency: int,
    tags: list[str] | None = None,
    limit: int | None = None,
    rng: random.Random | None = None,
    picture_files=None,
) -> tuple[list[str], int]:
    """The first lines of prompts.jsonl for one stage (Show command, tests), and how many there are
    in total. Whole files (the agent, the Download) are made one line at a time with prompt_file_rows.
    limit = build only the first lines, the total is still the full count."""
    total, line = prompt_file_rows(engine, config, concurrency, tags, rng, picture_files)
    count = total if limit is None else min(limit, total)
    return [line(i) for i in range(count)], total


def prompt_file_rows(
    engine: str,
    config: dict,
    concurrency: int,
    tags: list[str] | None = None,
    rng: random.Random | None = None,
    picture_files=None,
):
    """How many lines prompts.jsonl has for one stage, and a function that makes line i. The lines are
    made only when asked for, so a big file is never held in memory whole.

    tags = the real tags while a run is going (stage_tags). Without them (Show command and its
    Download, which makes them for one stage) tagged prompts get [xxxxxx]: the real tags are never saved.
    rng = shuffle the order (a running stage with "Randomized prompt order"); Show command keeps
    the list order, because every stage gets a new random order.
    picture_files(row, picture ids) = the files of one row's pictures (the agent); Show command
    names them picture-<id>."""
    prompts = config["prompts"]
    if tags is not None:
        total = len(tags)
        text_of = lambda row: tag_prompt(tags[row], prompts[row % len(prompts)])
    elif config.get("unique_prompts"):
        total = tagged_row_count(config)
        text_of = lambda row: tag_prompt(TAG_PLACEHOLDER, prompts[row % len(prompts)])
    elif engine == "guidellm":
        total = stage_prompt_rows(config, concurrency)  # repeated until one row per request
        text_of = lambda row: prompts[row % len(prompts)]
    else:
        total, text_of = len(prompts), prompts.__getitem__  # AIPerf repeats the file by itself
    order = stage_order(total, len(prompts), rng) if rng is not None and config.get("random_order") else None
    files_of = picture_files or picture_placeholder
    make_row = guidellm_row if engine == "guidellm" else aiperf_row

    def line(i: int) -> str:
        row = order[i] if order else i
        picture_ids = row_pictures(config, row)
        return make_row(config, text_of(row), files_of(row, picture_ids) if picture_ids else [])

    return total, line


def stage_file(engine: str, config: dict, concurrency: int, repetition: int) -> Iterator[str]:
    """The prompts.jsonl of one stage (level and repetition) for Show command's Download: real
    tags and the random order, never saved. The lines are made while the file is sent, like the agent
    writes them, so a big file is never held in memory whole. The seed comes from the settings, so the
    same choice always gives the same file."""
    ctx = StageContext(config, "", "", "", True, "", lambda: False, seed=download_seed(config))
    ctx.set_stage(repetition, concurrency)
    total, line = ctx.stage_rows(engine, stage_concurrency(config, concurrency))
    return file_pieces(line, total)


def file_pieces(line, total: int, piece_size: int = 1_000_000) -> Iterator[str]:
    """Lines 0 .. total-1 joined into pieces of about 1 MB. Sending one line at a time made a 200 MB
    Download 6x slower and twice as big compressed (every piece is compressed on its own); 1 MB
    pieces are as fast and small as sending the file whole, with about 1 MB in memory."""
    piece, length = [], 0
    for i in range(total):
        text = line(i) + "\n"
        piece.append(text)
        length += len(text)
        if length >= piece_size:
            yield "".join(piece)
            piece, length = [], 0
    if piece:
        yield "".join(piece)


def stage_zip(
    engine: str, config: dict, concurrency: int, repetition: int, picture_data: dict[int, tuple[bytes, str]]
) -> Path:
    """The prompt files of one stage with their pictures, as a .zip for Show command's Download (a suite
    with pictures): the same files the engine gets, with paths relative to the folder it is unzipped
    in (prompts.jsonl, pictures-2.jsonl ..., pictures/). With "Avoid prefix-cache hits" the pictures are
    the stage's one-pixel copies, the same as the agent makes. Returns the zip in a temporary folder
    that the caller removes. picture_data = picture id -> (bytes, media type)."""
    work = Path(tempfile.mkdtemp(prefix="download-"))
    files = work / "files"
    (files / "pictures").mkdir(parents=True)
    originals = work / "originals"
    originals.mkdir()
    ctx = StageContext(config, "", "", "", True, "", lambda: False, seed=download_seed(config))
    ctx.set_stage(repetition, concurrency)
    # Without copies the files point to the pictures themselves, so those go in the zip.
    picture_folder = originals if ctx.unique_pictures() else files / "pictures"
    for picture_id, (data, media_type) in picture_data.items():
        ctx.picture_paths[picture_id] = write_picture(picture_folder, picture_id, data, media_type)
    write_prompt_file(ctx, engine, stage_concurrency(config, concurrency), files)
    relative_files(files)
    archive = work / "prompts.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        for path in sorted(files.rglob("*")):
            if path.is_file():
                # Pictures are compressed already; only the text files are worth compressing.
                method = zipfile.ZIP_DEFLATED if path.suffix == ".jsonl" else zipfile.ZIP_STORED
                zip_file.write(path, path.relative_to(files).as_posix(), compress_type=method)
    return archive


def relative_files(folder: Path) -> None:
    """Make the picture paths in the .jsonl files of folder relative to it (pictures/12.jpg)."""
    absolute = json.dumps(str(folder) + os.sep)[1:-1]
    for path in folder.glob("*.jsonl"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(absolute, ""), encoding="utf-8")


def file_preview(lines: list[str], total: int | None = None) -> str:
    """A prompt file for Show command: the first lines (at most PREVIEW_LINES and PREVIEW_CHARS
    characters, long lines cut) and how many there are. It is for reading only: the whole file
    comes from Download."""
    total = len(lines) if total is None else total
    shown, count = "", 0
    for line in lines[:PREVIEW_LINES]:
        if len(shown) >= PREVIEW_CHARS:
            break
        if len(line) > PREVIEW_LINE_CHARS:
            line = line[:PREVIEW_LINE_CHARS] + f" ... ({len(line) - PREVIEW_LINE_CHARS:,} more characters)"
        shown += line + "\n"
        count += 1
    if total > count:
        shown += f"... {total - count:,} more lines ({total:,} in total). Download has the whole file.\n"
    return shown


def order_note(config: dict, shown_real: bool = False) -> str:
    """Note for a suite with "Randomized prompt order" on (empty when it is off). shown_real = Show
    command, whose preview has the stage's real order; a run's saved Reproduce is in list order."""
    if not config.get("random_order"):
        return ""
    if shown_real:
        return "The app shuffles the prompt order at every level and repetition; the preview and Download show this level and repetition in its order. "
    return "The app shuffles the prompt order at every level and repetition; the preview here is in list order, Download gives one stage in its order. "


def tagged_note(config: dict, shown_real: bool = False) -> str:
    """Note for a suite with "Avoid prefix-cache hits" on. shown_real = Show command, whose preview has
    the real tags of the chosen stage (never saved); a run's saved Reproduce shows [xxxxxx]."""
    when = (
        "every count of unique prompts gets new tags, the same for all its repetitions"
        if is_cache_test(config)
        else "every level and repetition gets new tags"
        if config.get("tags_per_level")
        else "every repetition gets new tags, used for all its levels"
    )
    shown = (
        "the preview and Download show the tags of this level and repetition"
        if shown_real
        else f"[{TAG_PLACEHOLDER}] here"
    )
    return (
        f"prompts.jsonl: {tagged_row_count(config):,} prompts. The app puts a random tag before each one "
        f"({shown}); {when}. The tags are not saved."
    )


def work_folder() -> str:
    """Where run and stage folders go: the agent's disk folder when there is a writable one, else
    the temp folder (older compose files have no disk folder for the agent)."""
    path = os.environ.get(WORK_DIR_ENV, "")
    return path if path and os.access(path, os.W_OK) else tempfile.gettempdir()


def remove_leftover_prompt_files() -> int:
    """At start-up: delete prompt copies an older version or a crash left behind (stage folders,
    GuideLLM's dataset cache in the home folder, AIPerf's temporary files). Returns how many."""
    patterns = ("run-*", "guidellm-*", "aiperf-*", "preview-*", "aiperf_mmap_*")
    folders = {Path(tempfile.gettempdir()), Path(work_folder())}
    leftovers = [p for folder in folders for pattern in patterns for p in folder.glob(pattern)]
    leftovers.append(Path(os.environ.get("HOME", "/tmp")) / ".cache" / "huggingface" / "datasets")
    removed = 0
    for path in leftovers:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed


def write_prompt_file(ctx: "StageContext", engine: str, concurrency: int, folder: Path) -> int:
    """Write this stage's prompts.jsonl (tags and order made for the stage) and return its line count.
    Show command (dry run) writes nothing: it only needs the count, and a big file would be slow."""
    if ctx.dry_run:
        return prompt_file_lines(engine, ctx.config, concurrency, limit=0)[1]
    ctx.stage_folder, ctx.copies_bytes, ctx.copy_digests = folder, 0, set()
    total, line = ctx.stage_rows(engine, concurrency)
    extra = guidellm_picture_file_count(ctx.config) if engine == "guidellm" else 0
    names = ["prompts.jsonl"] + [f"pictures-{n}.jsonl" for n in range(2, extra + 2)]
    with contextlib.ExitStack() as stack:
        files = [stack.enter_context(open(folder / name, "w", encoding="utf-8")) for name in names]
        for i in range(total):  # each line is made, written and forgotten
            for file, text in zip(files, split_guidellm_line(line(i), extra), strict=True):
                file.write(text + "\n")
    return total


def write_picture(folder: Path, picture_id: int, data: bytes, media_type: str) -> Path:
    """Save one of the run's pictures for the engines. WebP is saved as PNG: AIPerf reads only PNG and
    JPEG (GuideLLM re-encodes every picture anyway)."""
    from PIL import Image

    path = folder / picture_file_name(picture_id, media_type)
    if media_type.startswith("image/webp"):
        with Image.open(io.BytesIO(data)) as picture:
            picture.save(path, "PNG")
    else:
        path.write_bytes(data)
    return path


def picture_file_name(picture_id: int, media_type: str) -> str:
    """The file name a picture gets for the engines and in the Download's .zip (WebP becomes PNG)."""
    extension = PICTURE_EXTENSIONS.get(media_type.split(";")[0].strip(), "png")
    return f"{picture_id}.{'png' if extension == 'webp' else extension}"


def changed_pixel_copy(source: Path, target: Path, rng: random.Random, random_colour: bool = False) -> None:
    """A copy of a picture with one pixel changed (inverted), so a server that remembers pictures by
    their content treats it as new. Saved as JPEG (quality 90), as GuideLLM sends every picture anyway:
    a stage can need thousands of copies, and PNG copies would be several times bigger."""
    from PIL import Image

    with Image.open(source) as original:
        picture = original.convert("RGB")
    x, y = rng.randrange(picture.width), rng.randrange(picture.height)
    colour = (
        tuple(rng.randrange(256) for _ in range(3))
        if random_colour
        else tuple(255 - c for c in picture.getpixel((x, y)))
    )
    picture.putpixel((x, y), colour)
    picture.save(target, "JPEG", quality=90)


# ------------------------------------------------------------------ running a stage


class StageContext:
    """Everything an engine needs to run one stage."""

    def __init__(
        self,
        config: dict,
        model: str,
        base_url: str,
        api_key: str,
        tls_verify: bool,
        ca_bundle: str,
        is_cancelled,
        seed: int | None = None,
    ):
        self.base_config = config  # the suite settings as saved
        self.config = config  # the settings of the current stage (a cache test: per count)
        self.model = model
        self.base_url = base_url
        self.api_key = api_key
        self.tls_verify = tls_verify
        self.ca_bundle = ca_bundle
        self.is_cancelled = is_cancelled  # function: has the user cancelled the run?
        self.reproduce = None  # filled by the first stage, shown on the run page
        self.dry_run = False  # True = only build the command (suite window preview)
        # The run's seed: random for a run, from the settings for a Download. Memory only.
        self.seed = random.randrange(1 << 62) if seed is None else seed
        self.repetition, self.concurrency = 1, None
        self._tag_seed = None
        self.tags = None  # "Avoid prefix-cache hits": the tags of this stage (stage_tags)
        self.picture_paths: dict[int, Path] = {}  # the run's pictures, written by the agent
        self.picture_types: dict[int, str] = {}  # Show command: picture id -> media type, for file names
        self.stage_folder: Path | None = None  # where this stage's unique picture copies go
        self.copies_bytes = 0  # their size so far
        self.copy_digests: set[str] = set()  # their contents, so no two are the same
        self.set_stage(1, None)

    def set_stage(self, repetition: int, concurrency: int | None):
        """Before each stage: make its tags (only when they change, see tag_seed)."""
        self.repetition, self.concurrency = repetition, concurrency
        if is_cache_test(self.base_config):
            # concurrency = the count of unique prompts; the stage runs with its own prompt list.
            self.config = cache_stage_config(self.base_config, concurrency or self.base_config["cache_counts"][0])
        key = tag_seed(self.config, self.seed, repetition, concurrency)
        if key != self._tag_seed:
            self._tag_seed = key
            self.tags = stage_tags(self.config, random.Random(key))

    def order_rng(self) -> random.Random | None:
        """The random order of this stage's prompt file, or None (list order) when the suite's
        "Randomized prompt order" is off or only the command is being built (Show command)."""
        if not self.config.get("random_order") or self.dry_run:
            return None
        return random.Random(order_seed(self.seed, self.repetition, self.concurrency))

    def preview_file(self, engine: str, concurrency: int) -> str:
        """The first lines of prompts.jsonl for the command shown next to it.
        Show command (dry run, never saved): this stage's real tags and order, the
        same as its Download. A running stage (its Reproduce is saved with the run): [xxxxxx] in place
        of the tags and list order, so no tagged or shuffled copy is ever stored."""
        if self.dry_run:
            rng = (
                random.Random(order_seed(self.seed, self.repetition, self.concurrency))
                if self.config.get("random_order")
                else None
            )
            lines, total = prompt_file_lines(
                engine,
                self.config,
                concurrency,
                self.tags,
                limit=PREVIEW_LINES,
                rng=rng,
                picture_files=self.preview_picture_files,
            )
        else:
            lines, total = prompt_file_lines(
                engine, self.config, concurrency, limit=PREVIEW_LINES, picture_files=self.preview_picture_files
            )
        if engine == "guidellm":
            count = guidellm_picture_file_count(self.config)
            lines = [split_guidellm_line(line, count)[0] for line in lines]
        return file_preview(lines, total)

    def preview_picture_files(self, row: int, picture_ids: list[int]) -> list[str]:
        """The picture files of one row as the Download's .zip names them (stage_zip): pictures/<id>.jpg,
        or with "Avoid prefix-cache hits" the row's copies, pictures/<row>-<place>.jpg."""
        if self.unique_pictures():
            return [f"pictures/{row}-{place}.jpg" for place in range(len(picture_ids))]
        return [f"pictures/{self.picture_name(picture_id)}" for picture_id in picture_ids]

    def picture_name(self, picture_id: int) -> str:
        if picture_id in self.picture_paths:  # the agent: the file it saved
            return self.picture_paths[picture_id].name
        return picture_file_name(picture_id, self.picture_types.get(picture_id, "image/jpeg"))

    def stage_rows(self, engine: str, concurrency: int):
        """The prompt file of this stage, as the engine gets it (tags and order made for this stage): how
        many lines, and a function that makes line i (see prompt_file_rows)."""
        files = self.picture_files if self.picture_paths else None
        return prompt_file_rows(engine, self.config, concurrency, self.tags, self.order_rng(), files)

    def stage_lines(self, engine: str, concurrency: int) -> tuple[list[str], int]:
        """All lines of this stage's prompt file at once (tests)."""
        total, line = self.stage_rows(engine, concurrency)
        return [line(i) for i in range(total)], total

    def unique_pictures(self) -> bool:
        # The same switch as the tags: a tagged prompt gets its own picture copies.
        return bool(self.config.get("unique_prompts"))

    def picture_files(self, row: int, picture_ids: list[int]) -> list[str]:
        """The files of one row's pictures: the run's own, or with "Avoid prefix-cache hits" a copy
        per row with one pixel changed (seeded like the tags, so the same tag gets the same copy)."""
        source_of = self.picture_paths.__getitem__
        if not self.unique_pictures() or self.stage_folder is None:
            return [str(self.picture_paths[picture_id]) for picture_id in picture_ids]
        folder = self.stage_folder / "pictures"
        folder.mkdir(exist_ok=True)
        files = []
        for place, picture_id in enumerate(picture_ids):
            source = source_of(picture_id)
            target = folder / f"{row}-{place}.jpg"
            if not target.exists():
                self.make_unique_copy(source, target, random.Random(f"{self._tag_seed}:picture:{row}:{place}"))
                self.copies_bytes += target.stat().st_size
                self.check_copies_size()
            files.append(str(target))
        return files

    def make_unique_copy(self, source: Path, target: Path, rng: random.Random) -> None:
        """A one-pixel copy that differs from every other copy of this stage: two copies can pick the
        same pixel (often in a small picture), so a copy that matches one already made gets one more
        pixel changed until it is new."""
        changed_pixel_copy(source, target, rng)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        for _ in range(COPY_RETRIES):
            if digest not in self.copy_digests:
                break
            changed_pixel_copy(target, target, rng, random_colour=True)
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
        self.copy_digests.add(digest)

    def check_copies_size(self) -> None:
        if self.copies_bytes > UNIQUE_PICTURES_MAX_BYTES:
            raise ValueError(
                "The unique picture copies of this stage would take more than "
                f"{UNIQUE_PICTURES_MAX_BYTES // 1024**3} GB: use smaller pictures, fewer requests per level, "
                'or turn off "Avoid prefix-cache hits"'
            )

    def record_reproduce(
        self,
        engine: str,
        command: list[str],
        folder: Path,
        concurrency: int,
        files: dict[str, str],
        env: dict[str, str],
        note: str = "",
    ):
        """Remember how the first stage was started, so anyone can repeat it by hand.

        Paths are made relative and the API key is replaced by a placeholder.
        """
        if self.reproduce is not None:
            return

        def clean(text: str) -> str:
            text = text.replace(str(folder) + "/", "").replace(str(folder), ".")
            return hide_key(text, self.api_key)

        self.reproduce = {
            "concurrency": concurrency,
            "level": self.concurrency or concurrency,  # a cache test: the count of unique prompts
            "install": f"pip install {engine}=={engine_version(engine)}",
            "command": self.unzip_lines(self.concurrency or concurrency)
            + clean(" ".join([f"{k}={v}" for k, v in env.items()] + [shlex.quote(c) for c in command])),
            "files": {name: clean(content) for name, content in files.items()},
            "note": (
                (
                    f"Command for one stage: {self.concurrency:,} unique prompts at concurrency {concurrency}. "
                    f"The app runs it once per count and repetition, with the prompt file of that count. {note}"
                )
                if is_cache_test(self.config)
                else (
                    f"Command for one stage at concurrency {concurrency}. The app runs it once per "
                    f"concurrency level and repetition, changing only the concurrency. {note}"
                )
            ).strip(),
        }

    def unzip_lines(self, level: int) -> str:
        """Prompts with pictures: Download gives a .zip (stage_zip), unzipped before the command runs."""
        if not self.config.get("prompt_images"):
            return ""
        name = f"{level}-unique" if is_cache_test(self.config) else f"level-{level}"
        return (
            "# These prompts have pictures: the Download next to prompts.jsonl gives a .zip with the prompt "
            "files and a pictures folder. Unzip it here first.\n"
            f"unzip -o prompts-{name}-repetition-{self.repetition}.zip\n"
        )

    @property
    def request_body_extras(self) -> dict:
        """Sampling settings merged into every request, for all engines."""
        return {"temperature": self.config["temperature"], **self.config["extra_body"]}

    def request_count(self, concurrency: int) -> int:
        """Requests per stage (see stage_request_count)."""
        return stage_request_count(self.config, concurrency)

    def prompt_rows(self, concurrency: int) -> int:
        return stage_prompt_rows(self.config, concurrency)


TOOL_EXTRA_S = 600  # for a tool to start, and to work out the results of many requests
LOG_TAIL = 1500  # characters of the tool's output shown in a stage error


def key_forms(api_key: str) -> list[str]:
    """Every way the key can appear in a command or log: as written, in JSON, shell-quoted, in a URL."""
    if not api_key:
        return []
    forms = {api_key, json.dumps(api_key)[1:-1], shlex.quote(api_key), urllib.parse.quote(api_key, safe="")}
    return sorted(forms, key=len, reverse=True)  # longest first, so no form is left half hidden


def hide_key(text: str, api_key: str, placeholder: str = "YOUR_API_KEY") -> str:
    for form in key_forms(api_key):
        text = text.replace(form, placeholder)
    return text


def log_tail(log_path: Path, api_key: str) -> str:
    """The end of a tool's output with the key hidden. Read longer than shown, so a key cut at the
    start of the read part is not shown either."""
    margin = 2 * max((len(form) for form in key_forms(api_key)), default=0)
    with open(log_path, "rb") as log:
        log.seek(0, os.SEEK_END)
        log.seek(max(0, log.tell() - 4 * (LOG_TAIL + margin)))
        text = log.read().decode("utf-8", errors="replace")
    return hide_key(text, api_key)[-LOG_TAIL:]


# When GuideLLM's workers cannot start, the end of its output says only "Worker process group startup
# failed: error_event is set"; each worker's reason (a failed /health call, a worker that died) is printed
# well before that end. Such lines are put in front of the kept end (run #140, 2026-11-23).
CAUSE_MARKS = ("Backend validation request failed", "died unexpectedly", "httpx.HTTPStatusError", "httpx.ConnectError")
CAUSE_SEARCH_BYTES = 256_000
CAUSE_MAX = 450


def failure_text(log_path: Path, api_key: str) -> str:
    """The end of a failed tool's output, with the lines that say why in front when the end lacks them."""
    tail = log_tail(log_path, api_key)
    missing = [line for line in cause_lines(log_path, api_key) if line not in tail]
    if not missing:
        return tail
    causes = " | ".join(missing)[:CAUSE_MAX]
    return f"Why: {causes}. Last output: {tail[-(LOG_TAIL - CAUSE_MAX) :]}"


def cause_lines(log_path: Path, api_key: str) -> list[str]:
    with open(log_path, "rb") as log:
        size = log.seek(0, os.SEEK_END)
        log.seek(max(0, size - CAUSE_SEARCH_BYTES))
        text = log.read().decode("utf-8", errors="replace")
    if size > CAUSE_SEARCH_BYTES:  # read from the middle: its first line may start halfway
        text = text.split("\n", 1)[-1]
    text = hide_key(text, api_key)
    found = [
        line.strip()
        for line in text.splitlines()
        if any(mark in line for mark in CAUSE_MARKS) and "encountered an error" not in line  # repeats
    ]
    return [line.removeprefix("RuntimeError: ") for line in dict.fromkeys(found)]


# ---- out of memory
# When the agent reaches its memory limit, the kernel stops its biggest process: for AIPerf its
# dataset_manager, for GuideLLM one of its processes. The agent itself keeps running (no restart, no
# "OOMKilled"), and the engine only says that a process died, or hangs (runs #38 and #39, 2026-12-24).
# The kernel counts these kills for the container: cgroup v2 memory.events, v1 memory.oom_control.
CGROUP_ROOT = Path("/sys/fs/cgroup")
NO_LIMIT_BYTES = 1 << 60  # cgroup v1 writes a huge number when there is no limit
# AIPerf writes these lines when one of its processes is gone. Then it waits instead of ending (a
# process it needs), or goes on without it (a worker: its requests in flight are lost, 2026-12-26).
ENGINE_GAVE_UP_MARKS = (
    "was reaped during the benchmark",
    "died unexpectedly",
    "dropping it and continuing the benchmark without it",
)
ENGINE_LOG_CHECK_S = 2.0


def memory_kills() -> int | None:
    """How many processes the kernel has stopped in this container for lack of memory (None = unknown)."""
    for name in ("memory.events", "memory/memory.oom_control"):
        with contextlib.suppress(OSError, ValueError):
            for line in (CGROUP_ROOT / name).read_text().splitlines():
                key, _, value = line.partition(" ")
                if key == "oom_kill":
                    return int(value)
    return None


def memory_limit_bytes() -> int | None:
    """This container's memory limit (None = no limit, or unknown)."""
    for name in ("memory.max", "memory/memory.limit_in_bytes"):
        with contextlib.suppress(OSError, ValueError):
            text = (CGROUP_ROOT / name).read_text().strip()
            if text == "max":
                return None
            limit = int(text)
            return None if limit >= NO_LIMIT_BYTES else limit
    return None


def memory_size_text(size: int) -> str:
    gigabytes = size / 1024**3
    return f"{gigabytes:.1f}".removesuffix(".0") + " GB"


def out_of_memory_text(tool: str, limit: int | None) -> str:
    limit_text = f" (its limit is {memory_size_text(limit)})" if limit else ""
    workers = ", or fewer Max worker processes" if tool == "aiperf" else ""
    return (
        f"The agent ran out of memory{limit_text}, so the system stopped part of {ENGINE_LABELS.get(tool, tool)}. "
        "Give the agent more memory, or make the test smaller: shorter prompts or system prompt, fewer prompts, "
        f"shorter or fewer levels{workers}."
    )


# ---- engine watch: is it still sending requests?
# Seen from outside, without trusting what the engine prints: while it works, its own processes hold a
# connection out (to the model server). None for this long: it stopped working, however it got stuck, or
# the model server cannot be reached (the engine then keeps trying without a connection).
# Measured longest quiet stretches: 38 s at the start (AIPerf loading 200,000 prompts), 32 s at the end
# (AIPerf working out 336,000 requests); this is about 8 times that.
ENGINE_QUIET_S = 300
ENGINE_WATCH_S = 5.0
PROC_TCP_TABLES = ("/proc/net/tcp", "/proc/net/tcp6")
ESTABLISHED = "01"


def established_connections(tables: list[str]) -> list[tuple[str, str, str]]:
    """(local address, remote address, socket inode) of each established TCP connection."""
    found = []
    for text in tables:
        for line in text.splitlines()[1:]:
            fields = line.split()
            if len(fields) > 9 and fields[3] == ESTABLISHED:
                found.append((fields[1], fields[2], fields[9]))
    return found


def outside_connections(connections: list[tuple[str, str, str]], inodes: set[str]) -> int:
    """The engine's connections whose other end is not one of its own processes."""
    ours = [c for c in connections if c[2] in inodes]
    own_ends = {local for local, _, _ in ours}
    return sum(1 for _, remote, _ in ours if remote not in own_ends)


def socket_inodes(pids: list[int]) -> set[str]:
    inodes = set()
    for pid in pids:
        with contextlib.suppress(OSError):  # ended meanwhile
            for fd in Path(f"/proc/{pid}/fd").iterdir():
                with contextlib.suppress(OSError):
                    target = os.readlink(fd)
                    if target.startswith("socket:["):
                        inodes.add(target[8:-1])
    return inodes


def engine_is_sending(started: "tool_process.Started") -> bool:
    tables = []
    for path in PROC_TCP_TABLES:
        with contextlib.suppress(OSError):
            tables.append(Path(path).read_text())
    inodes = socket_inodes(tool_process.engine_pids(started))
    return outside_connections(established_connections(tables), inodes) > 0


def engine_gave_up_line(log_path: Path, api_key: str, read_from: int) -> tuple[str | None, int]:
    """AIPerf's line saying one of its processes ended (None = not there), in the whole lines written
    since `read_from`, and where the next check starts. Not only the end: thousands of warnings can
    follow the line within seconds."""
    with open(log_path, "rb") as log:
        log.seek(read_from)
        new = log.read()
    whole = new[: new.rfind(b"\n") + 1]
    for line in whole.decode("utf-8", errors="replace").splitlines():
        if any(mark in line for mark in ENGINE_GAVE_UP_MARKS):
            return hide_key(line.strip(), api_key), read_from + len(whole)
    return None, read_from + len(whole)


def tool_limit_s(config: dict) -> float | None:
    """How long a tool may take for one stage before it counts as stuck. Only fixed-time stages have
    one (the others end when their requests do), far above what they need: it must never stop a
    healthy stage, only one that would hold up its agent forever."""
    if config["load_mode"] != "duration":
        return None
    return 2 * config["duration_seconds"] + config["request_timeout_s"] + TOOL_EXTRA_S


async def run_tool(
    command: list[str], env: dict, folder: Path, ctx: StageContext, limit_s: float | None = None
) -> None:
    """Start an external tool and wait for it. It is stopped when the run is cancelled, or after
    `limit_s` (then the stage fails)."""
    log_path = folder / "tool.log"
    # The tools keep copies of the prompt file: GuideLLM in its dataset cache, AIPerf in temporary
    # files. Both go into the stage folder, which is deleted when the stage ends, so no tagged or
    # shuffled prompts stay on disk. The tokenizer download cache stays shared (no prompts in it).
    scratch = folder / "tool-temp"
    scratch.mkdir(exist_ok=True)
    keep_out = {
        "HF_DATASETS_CACHE": str(scratch / "datasets"),
        "TMPDIR": str(scratch),
        "TIKTOKEN_CACHE_DIR": os.environ.get(
            "TIKTOKEN_CACHE_DIR", os.path.join(tempfile.gettempdir(), "data-gym-cache")
        ),
    }
    with open(log_path, "wb") as log:
        # Its own process group, so a cancel (or the run's time limit) stops it with everything
        # it started; whatever it leaves running when it ends is stopped too (tool_process).
        started = await tool_process.start(
            command,
            {**os.environ, **env, **keep_out, "HOME": os.environ.get("HOME", "/tmp"), "NO_COLOR": "1"},
            folder,
            log,
        )
        process = started.process
        waiter = asyncio.create_task(process.wait())
        give_up = None if limit_s is None else time.monotonic() + limit_s
        kills_at_start = memory_kills()
        next_log_check = time.monotonic() + ENGINE_LOG_CHECK_S
        stuck = out_of_memory = quiet = False
        gave_up = None
        log_read_to = 0
        last_sent = next_watch = time.monotonic()
        try:
            while not waiter.done() and not (stuck or out_of_memory or gave_up or quiet):
                if ctx.is_cancelled():
                    break
                await asyncio.wait([waiter], timeout=0.5)
                out_of_memory = (memory_kills() or 0) > (kills_at_start or 0)
                clock = time.monotonic()
                if not waiter.done() and clock >= next_log_check:
                    gave_up, log_read_to = engine_gave_up_line(log_path, ctx.api_key, log_read_to)
                    next_log_check = clock + ENGINE_LOG_CHECK_S
                if not waiter.done() and clock >= next_watch:
                    if engine_is_sending(started):
                        last_sent = clock
                    quiet = clock - last_sent >= ENGINE_QUIET_S
                    next_watch = clock + ENGINE_WATCH_S
                stuck = not waiter.done() and give_up is not None and clock >= give_up
        finally:
            await tool_process.stop_all(started)
            waiter.cancel()
    if ctx.is_cancelled():
        return
    tool = Path(command[0]).name
    if out_of_memory or (memory_kills() or 0) > (kills_at_start or 0):
        raise RuntimeError(out_of_memory_text(tool, memory_limit_bytes()))
    if not gave_up:  # it may have ended well after going on without a process
        gave_up, _ = engine_gave_up_line(log_path, ctx.api_key, log_read_to)
    tail = failure_text(log_path, ctx.api_key)
    if gave_up:
        raise RuntimeError(
            f"{ENGINE_LABELS.get(tool, tool)} stopped working: one of its processes ended, so the stage was stopped. "
            f"Its words: {gave_up[:CAUSE_MAX]}. Last output: {tail}"
        )
    if quiet:
        raise RuntimeError(
            f"{ENGINE_LABELS.get(tool, tool)} sent no requests for {quiet_text(ENGINE_QUIET_S)}, so the stage was "
            f"stopped: it stopped working, or it cannot reach the model server. Its last output: {tail}"
        )
    if stuck:
        raise RuntimeError(
            f"{command[0]} did not end and was stopped after {limit_s / 60:.0f} minutes, "
            f"far longer than this fixed-time level needs. Its last output: {tail}"
        )
    if process.returncode != 0 and not ctx.is_cancelled():
        raise RuntimeError(f"{command[0]} exited with code {process.returncode}: {tail}")


def quiet_text(seconds: float) -> str:
    amount, unit = (seconds / 60, "minute") if seconds >= 60 else (seconds, "second")
    return f"{amount:g} {unit}{'' if amount == 1 else 's'}"


def finish_metrics(metrics: dict, rows: list[dict]) -> dict:
    """Parts that are the same for every engine."""
    # Token totals are whole numbers: GuideLLM 0.9.0 sums them as floats (365.99999999999994).
    for key in ("prompt_tokens", "completion_tokens"):
        if metrics.get(key) is not None:
            metrics[key] = round(metrics[key])
    metrics["error_rate"] = metrics["errors"] / metrics["requests"] if metrics["requests"] else 0.0
    # Token speeds from the stage's own tokens and time, the same way for every engine: AIPerf's
    # own figure was several times too high on very short stages (vLLM agreed with this one).
    if metrics.get("duration_s"):
        completion = metrics.get("completion_tokens") or 0
        metrics["output_tokens_per_s"] = completion / metrics["duration_s"]
        metrics["total_tokens_per_s"] = ((metrics.get("prompt_tokens") or 0) + completion) / metrics["duration_s"]
    # Speed of one stream after its first token. Neither tool reports it in the same way,
    # so it is derived for all engines from the per-request time between tokens.
    if not any(key.startswith("req_tokens_per_s") for key in metrics):
        metrics.update(stats.describe([r["tokens_per_s"] for r in rows if r["ok"]], "req_tokens_per_s"))
    return metrics


# ------------------------------------------------------------------ GuideLLM


async def run_guidellm(ctx: StageContext, concurrency: int, folder: Path) -> tuple[dict, list[dict]]:
    config = ctx.config
    options = config["guidellm"]
    root, version_path = split_base_url(ctx.base_url)
    api_path = "/v1/chat/completions" if config["api_mode"] == "chat" else "/v1/completions"

    # 1. Prompts as a JSON-lines file. GuideLLM stops when the file ends, so the
    #    prompts are repeated until there is one row per request. With "Avoid prefix-cache
    #    hits" the rows are the tagged prompts of the current repetition.
    #    With "Randomized prompt order" every stage (level and repetition) gets a new order.
    #    The file is only written for a real stage, in the stage's memory-only folder.
    total = write_prompt_file(ctx, "guidellm", concurrency, folder)

    # 2. Scenario file (kept in a file so the API key is not on the command line).
    backend = {
        "kind": "openai_http",
        "target": root,
        "model": ctx.model,
        "request_format": api_path,
        "verify": ctx.tls_verify,
        "timeout": config["request_timeout_s"],
        "http2": options["http2"],
        "max_tokens": config["max_tokens"],
        "extras": {"body": ctx.request_body_extras},
    }
    if not version_path:  # server without a /v1 prefix
        backend["api_routes"] = {api_path: api_path[len("/v1") :]}
    if ctx.api_key:
        backend["api_key"] = ctx.api_key
    profile = {"kind": "concurrent", "streams": concurrency}
    if options["warmup_fraction"] > 0:
        profile["warmup"] = options["warmup_fraction"]
    if options["cooldown_fraction"] > 0:
        profile["cooldown"] = options["cooldown_fraction"]
    if config["load_mode"] == "duration":
        constraint = {"kind": "max_duration", "seconds": config["duration_seconds"]}
    else:
        constraint = {"kind": "max_requests", "count": ctx.request_count(concurrency)}
    scenario = {
        "spec": {
            "backend": backend,
            "profile": profile,
            "data": [{"kind": "json_file", "path": str(folder / "prompts.jsonl")}]
            + [
                {"kind": "json_file", "path": str(folder / f"pictures-{n}.jsonl")}
                for n in range(2, 2 + guidellm_picture_file_count(config))
            ],
            "constraints": [constraint],
        }
    }
    scenario_path = folder / "scenario.json"
    scenario_path.write_text(json.dumps(scenario))
    scenario_path.chmod(0o600)

    # 3. Run it.
    report_path = folder / "report.json"
    command = [
        "guidellm",
        "run",
        "--config",
        str(scenario_path),
        "--output",
        f"kind=json,path={report_path}",
        "--disable-console-interactive",
    ]
    # The first PREVIEW_LINES lines (StageContext.preview_file: real tags in Show command only).
    sample = ctx.preview_file("guidellm", concurrency)
    file_note = (
        tagged_note(config, ctx.dry_run)
        if ctx.tags
        else f"prompts.jsonl: {total:,} lines (GuideLLM stops at the end of the file)."
    )
    ctx.record_reproduce(
        "guidellm",
        command,
        folder,
        concurrency,
        {"scenario.json": json.dumps(scenario, indent=2), "prompts.jsonl": sample},
        {},
        file_note + " " + order_note(config, ctx.dry_run) + "Concurrency is profile.streams in scenario.json.",
    )
    if ctx.dry_run:
        return {}, []
    await run_tool(command, {"SSL_CERT_FILE": ctx.ca_bundle}, folder, ctx, limit_s=tool_limit_s(config))
    if ctx.is_cancelled():
        return {}, []

    # 4. Copy GuideLLM's numbers into the common format.
    benchmark = (await asyncio.to_thread(read_json, report_path))["benchmarks"][0]  # can be hundreds of MB
    m = benchmark["metrics"]
    totals = m["request_totals"]
    # Fixed time: GuideLLM cancels the requests still running when the time is up and calls
    # them "incomplete". They were cut, not failed: left out of the results, only counted.
    cut_at_end = config["load_mode"] == "duration"
    cut = totals["incomplete"] if cut_at_end else 0
    metrics = {
        "requests": totals["total"] - cut,
        "ok": totals["successful"],
        "errors": totals["errored"] + totals["incomplete"] - cut,
        "cancelled_at_end": cut,
        "duration_s": benchmark["duration"],
        "requests_per_s": m["requests_per_second"]["successful"]["mean"],
        "output_tokens_per_s": m["output_tokens_per_second"]["successful"]["mean"],
        "total_tokens_per_s": m["tokens_per_second"]["successful"]["mean"],
        "prompt_tokens": m["prompt_token_count"]["successful"]["total_sum"],
        "completion_tokens": m["output_token_count"]["successful"]["total_sum"],
    }
    for name, source, scale in (
        ("ttft_ms", "time_to_first_token_ms", 1),
        ("latency_ms", "request_latency", 1000),  # seconds -> ms
        ("itl_ms", "inter_token_latency_ms", 1),
    ):
        dist = m[source]["successful"]
        if dist["count"]:
            values = {
                "mean": dist["mean"],
                "min": dist["min"],
                "max": dist["max"],
                **{p: dist["percentiles"][p] for p in ("p50", "p90", "p95", "p99")},
            }
            metrics.update({f"{name}_{stat}": values[stat] * scale for stat in STAT_NAMES})

    rows = []
    for status in ("successful", "errored") if cut_at_end else ("successful", "errored", "incomplete"):
        for r in benchmark["requests"].get(status) or []:
            itl = r.get("inter_token_latency_ms")
            rows.append(
                {
                    **EMPTY_ROW,
                    "ok": status == "successful",
                    "error": "" if status == "successful" else str(r.get("error") or status)[:500],
                    "offset_s": max(
                        0.0, (r.get("request_start_time") or benchmark["start_time"]) - benchmark["start_time"]
                    ),
                    "ttft_ms": r.get("time_to_first_token_ms"),
                    "latency_ms": r["request_latency"] * 1000 if r.get("request_latency") else None,
                    "itl_ms": itl,
                    "tokens_per_s": 1000 / itl if itl else None,
                    "prompt_tokens": r.get("prompt_tokens"),
                    "completion_tokens": r.get("output_tokens"),
                }
            )
    return finish_metrics(metrics, rows), rows


# ------------------------------------------------------------------ AIPerf


def _value(metric):
    """AIPerf record metrics are either a plain number or {"value": ..., "unit": ...}."""
    return metric.get("value") if isinstance(metric, dict) else metric


def read_json(path: Path):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def aiperf_result_rows(records_path: Path) -> list[dict]:
    """AIPerf's per-request records in the common row format: only the measured phase, not its own
    warm-up, with start times counted from the first request."""
    rows = []
    if records_path.exists():
        with records_path.open(encoding="utf-8") as records:
            for line in records:  # one line at a time: the file can be hundreds of MB
                record = json.loads(line)
                if record.get("metadata", {}).get("benchmark_phase", "profiling") == "profiling":
                    rows.append(aiperf_result_row(record))
    first_start = min((row["offset_s"] for row in rows), default=0)
    for row in rows:
        row["offset_s"] = (row["offset_s"] - first_start) / 1e9
    return rows


def aiperf_result_row(record: dict) -> dict:
    """One AIPerf record; offset_s is still its start in nanoseconds."""
    values = {key: _value(metric) for key, metric in (record.get("metrics") or {}).items()}
    error = record.get("error")
    return {
        **EMPTY_ROW,
        "ok": not error,
        "error": (error.get("message") or json.dumps(error) if isinstance(error, dict) else str(error))[:500]
        if error
        else "",
        "status_code": error.get("code") if isinstance(error, dict) else None,
        "offset_s": record.get("metadata", {}).get("request_start_ns") or 0,
        "ttft_ms": values.get("time_to_first_token"),
        "latency_ms": values.get("request_latency"),
        "itl_ms": values.get("inter_token_latency"),
        "tokens_per_s": values.get("output_token_throughput_per_user"),
        "prompt_tokens": values.get("usage_prompt_tokens", values.get("input_sequence_length")),
        "completion_tokens": values.get("usage_completion_tokens", values.get("output_sequence_length")),
    }


async def run_aiperf(ctx: StageContext, concurrency: int, folder: Path) -> tuple[dict, list[dict]]:
    config = ctx.config
    options = config["aiperf"]
    root, version_path = split_base_url(ctx.base_url)
    chat = config["api_mode"] == "chat"

    # 1. Prompts as a JSON-lines file (AIPerf repeats them by itself). With "Avoid prefix-cache
    #    hits" the file holds the tagged prompts of the current repetition.
    #    With "Randomized prompt order" every stage (level and repetition) gets a new order.
    #    The file is only written for a real stage, in the stage's memory-only folder.
    write_prompt_file(ctx, "aiperf", concurrency, folder)

    # 2. Command line.
    artifacts = folder / "artifacts"
    command = [
        "aiperf",
        "profile",
        "--model",
        ctx.model,
        "--url",
        root,
        "--endpoint-type",
        "chat" if chat else "completions",
        "--streaming",
        "--concurrency",
        str(concurrency),
        "--input-file",
        str(folder / "prompts.jsonl"),
        "--custom-dataset-type",
        aiperf_dataset_type(config),
        "--dataset-sampling-strategy",
        "sequential",  # prompts in file order, like GuideLLM
        "--output-tokens-mean",
        str(config["max_tokens"]),
        "--request-timeout-seconds",
        str(config["request_timeout_s"]),
        "--extra-inputs",
        json.dumps(ctx.request_body_extras),
        "--artifact-dir",
        str(artifacts),
        "--ui",
        "none",
        "--no-gpu-telemetry",
        "--no-server-metrics",  # the app reads /metrics itself, for every engine
    ]
    if config["load_mode"] == "duration":
        # After the time is up AIPerf waits this long for requests still running, then drops
        # them (its default is 30 s). "Let running requests finish": the request timeout, so
        # every request finishes or times out. "Cancel running requests": 0.
        grace = config["request_timeout_s"] if duration_end(config) == "finish" else 0
        command += ["--benchmark-duration", str(config["duration_seconds"]), "--benchmark-grace-period", f"{grace:g}"]
    else:
        command += ["--request-count", str(ctx.request_count(concurrency))]
    if not version_path:
        command += ["--custom-endpoint", "/chat/completions" if chat else "/completions"]
    if ctx.api_key:
        command += ["--api-key", ctx.api_key]
    if options["use_server_token_count"]:
        command += ["--use-server-token-count"]
    # Without this AIPerf tries to download a tokenizer named like the model, which fails
    # for served names such as "qwen3-0.6b". "builtin" needs no download.
    command += ["--tokenizer", options["tokenizer"] or "builtin"]
    if options["request_rate"] > 0:
        command += ["--request-rate", str(options["request_rate"]), "--arrival-pattern", options["arrival_pattern"]]
    if options["workers_max"] > 0:
        command += ["--workers-max", str(options["workers_max"])]

    # 3. Run it.
    tls_env = {} if ctx.tls_verify else {"AIPERF_HTTP_SSL_VERIFY": "false"}
    ctx.record_reproduce(
        "aiperf",
        command,
        folder,
        concurrency,
        {"prompts.jsonl": ctx.preview_file("aiperf", concurrency)},
        tls_env,
        (tagged_note(config, ctx.dry_run) + " " if ctx.tags else "")
        + order_note(config, ctx.dry_run)
        + "Concurrency is the --concurrency value.",
    )
    if ctx.dry_run:
        return {}, []
    await run_tool(command, {"SSL_CERT_FILE": ctx.ca_bundle, **tls_env}, folder, ctx, limit_s=tool_limit_s(config))
    if ctx.is_cancelled():
        return {}, []

    # 4. Per-request records. A big level has hundreds of MB of them: read in a worker thread, so the
    # agent goes on answering checks and sending progress meanwhile.
    rows = await asyncio.to_thread(aiperf_result_rows, artifacts / "profile_export.jsonl")

    # 5. Copy AIPerf's summary numbers into the common format.
    report = await asyncio.to_thread(read_json, artifacts / "profile_export_aiperf.json")

    def avg(key, default=0.0):
        return (report.get(key) or {}).get("avg", default)

    ok = sum(1 for row in rows if row["ok"])
    # AIPerf drops the requests it cancels at the time limit without a record, so their count is unknown.
    cut_unknown = config["load_mode"] == "duration" and duration_end(config) == "cancel"
    metrics = {
        "requests": len(rows),
        "ok": ok,
        "errors": len(rows) - ok,
        "cancelled_at_end": None if cut_unknown else 0,
        "duration_s": avg("benchmark_duration"),
        "requests_per_s": avg("request_throughput"),
        "output_tokens_per_s": avg("output_token_throughput"),
        "total_tokens_per_s": avg("total_token_throughput", avg("output_token_throughput")),
        "prompt_tokens": avg("total_usage_prompt_tokens", avg("total_isl")),
        "completion_tokens": avg("total_usage_completion_tokens", avg("total_output_tokens")),
    }
    for name, source in (
        ("ttft_ms", "time_to_first_token"),
        ("latency_ms", "request_latency"),
        ("itl_ms", "inter_token_latency"),
        ("req_tokens_per_s", "output_token_throughput_per_user"),
    ):
        dist = report.get(source)
        if dist and "p50" in dist:
            metrics.update({f"{name}_{stat}": dist["avg" if stat == "mean" else stat] for stat in STAT_NAMES})
    return finish_metrics(metrics, rows), rows


ADAPTERS = {"guidellm": run_guidellm, "aiperf": run_aiperf}


# ------------------------------------------------------------------ command preview and dispatch


async def preview_command(
    engine: str,
    config: dict,
    model: str,
    base_url: str,
    api_key: str,
    concurrency: int,
    repetition: int = 1,
    picture_types: dict[int, str] | None = None,
) -> dict:
    """The exact command and files the engine would get for one stage (level and repetition), without
    running it. Its prompts.jsonl preview has the same tags and order as that stage's Download (the
    seed comes from the settings, as in stage_file)."""
    folder = Path(tempfile.mkdtemp(prefix="preview-"))
    try:
        ctx = StageContext(config, model, base_url, api_key, True, "", lambda: False, seed=download_seed(config))
        ctx.dry_run = True
        ctx.picture_types = picture_types or {}
        ctx.set_stage(repetition, concurrency)  # a cache test: concurrency = the count of unique prompts
        await ADAPTERS[engine](ctx, stage_concurrency(config, concurrency), folder)
        pictures = bool(config.get("prompt_images"))  # Download gives a .zip with the pictures
        return {**ctx.reproduce, "system_prompt": system_prompt_note(config, engine), "pictures": pictures}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def system_prompt_note(config: dict, engine: str = "") -> str:
    """Which system prompt the command sends, and where it is in the command or files (Show command,
    Reproduce): sent untagged, so the server can cache it."""
    text = config.get("system_prompt") or ""
    if config.get("api_mode") != "chat":
        return "None: completions requests have no system message."
    if not text:
        return "None."
    name = config.get("system_prompt_name") or "Custom"
    where = (
        'the first turn ("role": "system") of every line of prompts.jsonl'
        if (engine or config.get("engine")) == "aiperf"
        else 'the "system_prompt" field of every line of prompts.jsonl'
    )
    return f"{name} ({len(text):,} characters), sent untagged in {where}."


async def run_external_stage(engine: str, ctx: StageContext, concurrency: int) -> tuple[dict, list[dict]]:
    """Run one stage with an external tool. Returns (common metrics, common request rows)."""
    if shutil.which(engine) is None:
        raise RuntimeError(f"The {ENGINE_LABELS[engine]} tool is not installed in this image")
    folder = Path(tempfile.mkdtemp(prefix=f"{engine}-", dir=work_folder()))
    try:
        return await ADAPTERS[engine](ctx, concurrency, folder)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
