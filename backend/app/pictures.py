"""Pictures on prompts (image prompt sets): checked, stored once per content, and removed when nothing uses them.

A prompt set keeps, next to its prompt texts, a list of picture ids per prompt (`prompt_images`, up to
MAX_PER_PROMPT each). Suites and runs copy that list with the texts, so a run keeps its pictures
while it exists. The pictures themselves live in the table `prompt_images` (the same on SQLite and
PostgreSQL, and part of every backup).
"""

import hashlib
import io
from datetime import UTC, datetime, timedelta

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import PromptImage, PromptSet, Revision, Run, Suite

MAX_PER_PROMPT = 4
MAX_BYTES = 10 * 1024 * 1024  # one picture
MAX_SET_BYTES = 500 * 1024 * 1024  # all pictures of one prompt set
MAX_PIXELS = 50_000_000  # guards against "decompression bombs"
FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


class PictureError(ValueError):
    """A picture that cannot be used; the message is for the user."""


def checked(data: bytes) -> tuple[str, int, int]:
    """(media type, width, height) of an uploaded picture, or PictureError."""
    if not data:
        raise PictureError("The file is empty")
    if len(data) > MAX_BYTES:
        raise PictureError(f"A picture can be at most {MAX_BYTES // (1024 * 1024)} MB")
    try:
        with Image.open(io.BytesIO(data)) as image:
            kind, (width, height) = image.format, image.size
            if width * height > MAX_PIXELS:
                raise PictureError("The picture has too many pixels (at most 50 million)")
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise PictureError("This is not a picture the app can read (use JPEG, PNG or WebP)") from exc
    if kind not in FORMATS:
        raise PictureError(f"{kind} pictures are not supported (use JPEG, PNG or WebP)")
    return FORMATS[kind], width, height


def store(db: Session, data: bytes, found: tuple[str, int, int] | None = None) -> PromptImage:
    """Save a picture, or find the same one saved before (same content = one row).
    found = what checked() already said about it."""
    media_type, width, height = found or checked(data)
    digest = hashlib.sha256(data).hexdigest()
    picture = db.scalar(select(PromptImage).where(PromptImage.sha256 == digest))
    if picture is None:
        picture = PromptImage(
            sha256=digest, media_type=media_type, width=width, height=height, size=len(data), data=data
        )
        db.add(picture)
        db.flush()
    return picture


def picture_out(picture: PromptImage) -> dict:
    return {
        "id": picture.id,
        "media_type": picture.media_type,
        "width": picture.width,
        "height": picture.height,
        "size": picture.size,
    }


def ids_of(prompt_images: list | None) -> set[int]:
    """Every picture id in a prompt_images list (one list of ids per prompt)."""
    return {picture_id for ids in prompt_images or [] for picture_id in ids or []}


def check_set_pictures(db: Session, prompt_images: list[list[int]]) -> None:
    """Every picture of a prompt set must exist, and all together stay within MAX_SET_BYTES."""
    wanted = ids_of(prompt_images)
    if not wanted:
        return
    sizes = dict(db.execute(select(PromptImage.id, PromptImage.size).where(PromptImage.id.in_(wanted))).all())
    missing = sorted(wanted - set(sizes))
    if missing:
        raise PictureError(f"Picture(s) {missing} no longer exist; add them again")
    total = sum(sizes[picture_id] for ids in prompt_images for picture_id in ids)
    if total > MAX_SET_BYTES:
        raise PictureError(f"All pictures of a set together can be at most {MAX_SET_BYTES // (1024 * 1024)} MB")


def info(db: Session, prompt_images: list | None) -> dict[int, dict]:
    """id -> picture_out for the pictures of a prompt list (no picture data)."""
    wanted = ids_of(prompt_images)
    if not wanted:
        return {}
    columns = (PromptImage.id, PromptImage.media_type, PromptImage.width, PromptImage.height, PromptImage.size)
    rows = db.execute(select(*columns).where(PromptImage.id.in_(wanted))).all()
    return {
        row.id: {"id": row.id, "media_type": row.media_type, "width": row.width, "height": row.height, "size": row.size}
        for row in rows
    }


def used_ids(db: Session) -> set[int]:
    """Pictures that a prompt set, a revision of one (it can be copied), a suite or a run still uses."""
    used = set()
    for prompt_images in db.scalars(select(PromptSet.prompt_images)):
        used |= ids_of(prompt_images)
    # Only the picture lists, never whole settings: a run's settings hold its prompts (often 100 KB or more).
    for table in (Suite, Run):
        for prompt_images in db.scalars(select(table.config["prompt_images"])):
            used |= ids_of(prompt_images)
    for prompt_images in db.scalars(select(Revision.data["prompt_images"]).where(Revision.kind == "prompt_set")):
        used |= ids_of(prompt_images)
    return used


def remove_unused(db: Session) -> int:
    """Delete the pictures nothing uses any more (run by the hourly clean-up). A picture uploaded in
    the last day is kept: its prompt set may not be saved yet. Returns how many were deleted; the
    caller commits."""
    used = used_ids(db)
    day_ago = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    recent = set(db.scalars(select(PromptImage.id).where(PromptImage.created_at > day_ago)))
    unused = [picture for picture in db.scalars(select(PromptImage.id)) if picture not in used | recent]
    for picture_id in unused:
        db.delete(db.get(PromptImage, picture_id))
    return len(unused)


def total_size(db: Session) -> tuple[int, int]:
    """(how many pictures, their bytes) for Settings -> Storage."""
    from sqlalchemy import func

    count, size = db.execute(select(func.count(PromptImage.id), func.coalesce(func.sum(PromptImage.size), 0))).one()
    return int(count), int(size)
