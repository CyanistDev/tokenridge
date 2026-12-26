"""Login, password hashing and role checks.

Credentials are sent as HTTP Basic auth. The login page sends them once to
/api/auth/login and gets a signed session cookie back; scripts can instead send
the Basic header on every API call.

Users sign in with a local account (username + password), or with SSO
(see sso.py). Scripts can send the Basic header of a local account on every call.

Roles (each one includes the one before it):
  reader - view everything and download reports
  tester - also create/edit endpoints and suites, start/cancel/rename runs
  admin  - also delete things, manage users, groups and settings

A user's role is the highest of: the role given to the user directly, and the
role of every group the user is in. "none" = signed in but no access yet.
"""

import base64
import binascii
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from collections import deque
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import audit, sso
from .config import INITIAL_ADMIN_PASSWORD, INITIAL_ADMIN_USERNAME
from .db import SessionDep, SessionLocal, User, new_session_key

log = logging.getLogger("tokenridge.auth")
# The same rule as for usernames made on the Access page (api.py UserIn).
USERNAME_RULE = re.compile(r"^[A-Za-z0-9._@-]+$")
ROLE_RANK = {"none": -1, "reader": 0, "tester": 1, "admin": 2}


def effective_role(user: User) -> str:
    """Highest of the user's own role and the roles of their groups."""
    roles = [user.role] + [group.role for group in user.groups]
    return max(roles, key=lambda role: ROLE_RANK.get(role, -1))


def session_token(user: User) -> str:
    """Stored in the cookie: the user's own random key. A new key (password change, Sign out
    everywhere) signs every old session out. "" never matches: a user without a key has no session."""
    return user.session_key or ""


def set_new_session_key(user: User) -> None:
    user.session_key = new_session_key()


def set_password_of(user: User, password: str) -> None:
    """A new password signs the user's other sessions out."""
    user.password_hash = hash_password(password)
    set_new_session_key(user)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except ValueError:
        return False


# Checked instead of a real hash for unknown names, so a sign-in takes as long whether the name exists or not.
UNKNOWN_USER_HASH = hash_password(secrets.token_urlsafe(16))


def create_initial_admin() -> None:
    """On the very first start (no users at all), make the admin account from ADMIN_USERNAME and
    ADMIN_PASSWORD. Never again after that: the database decides, so a password changed in the app
    stays changed. Other accounts are made by an admin on the Access page."""
    with SessionLocal() as db:
        if db.scalar(select(User.id).limit(1)) is not None:
            return
        username = INITIAL_ADMIN_USERNAME
        if not USERNAME_RULE.fullmatch(username) or len(username) > 64:
            log.warning("ADMIN_USERNAME %r is not a valid username - using 'admin'", username)
            username = "admin"
        password = INITIAL_ADMIN_PASSWORD
        if not password:
            password = secrets.token_urlsafe(12)
            log.warning("ADMIN_PASSWORD is not set - generated one for '%s': %s", username, password)
        db.add(User(username=username, role="admin", password_hash=hash_password(password)))
        db.commit()


def _basic_credentials(request: Request) -> tuple[str, str] | None:
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None
    username, sep, password = decoded.partition(":")
    return (username, password) if sep else None


# ---- password guessing: refuse after too many failed sign-ins

FAILURE_WINDOW_S = 15 * 60
# A name is locked only for the address the failures came from, so nobody can lock someone else out.
FAILURES_PER_USERNAME = 10
# Higher, because behind a proxy every user arrives from the proxy's one address.
FAILURES_PER_ADDRESS = 30
_failures: dict[tuple, deque[float]] = {}
_failures_lock = threading.Lock()


def _recent(key: tuple, clock: float) -> deque[float]:
    """The failures of `key` in the window. A key without any is not kept (checks add nothing)."""
    times = _failures.get(key, deque())
    while times and clock - times[0] > FAILURE_WINDOW_S:
        times.popleft()
    return times


def drop_old_failures(failures: dict, clock: float, window_s: float) -> None:
    """Forget names and addresses whose last failure is older than the window: the counters live as long
    as the app, so every name tried would otherwise stay in memory."""
    for key in [key for key, times in failures.items() if not times or clock - times[-1] > window_s]:
        del failures[key]


def _limits(username: str, address: str) -> tuple:
    return ((("user", username, address), FAILURES_PER_USERNAME), (("address", address), FAILURES_PER_ADDRESS))


def _wait_minutes(username: str, address: str) -> int:
    """Minutes until this name and address may try again (0 = now)."""
    clock = time.monotonic()
    with _failures_lock:
        waits = []
        for key, limit in _limits(username, address):
            times = _recent(key, clock)
            if len(times) >= limit:
                waits.append(times[-limit] + FAILURE_WINDOW_S - clock)
    return max(1, round(max(waits) / 60)) if waits else 0


def _remember_failure(username: str, address: str) -> None:
    clock = time.monotonic()
    with _failures_lock:
        drop_old_failures(_failures, clock, FAILURE_WINDOW_S)
        for key, _ in _limits(username, address):
            _failures.setdefault(key, deque()).append(clock)


def forget_failures() -> None:
    """For tests: start with no failed sign-ins."""
    with _failures_lock:
        _failures.clear()


def check_basic(request: Request, db: Session) -> User | None:
    creds = _basic_credentials(request)
    if not creds:
        return None
    username, address = creds[0].lower(), request.client.host if request.client else "unknown"
    minutes = _wait_minutes(username, address)
    if minutes:
        raise HTTPException(429, f"Too many failed sign-ins. Try again in {minutes} minutes.")
    user = db.scalar(
        select(User).where(User.username == creds[0], User.source == "local").options(selectinload(User.groups))
    )
    known = bool(user and user.password_hash)
    if verify_password(creds[1], user.password_hash if known else UNKNOWN_USER_HASH) and known:
        return user
    _remember_failure(username, address)
    # Not the typed name: people sometimes type their password into the username box.
    audit.record("", "Sign-in failed: wrong username or password", address=address, category="failed_sign_ins")
    return None


def current_user(request: Request, db: SessionDep) -> User:
    user = signed_in_user(request, db)
    db.commit()  # the connection goes back before the route waits for a worker thread (a full pool waited forever)
    return user


def signed_in_user(request: Request, db: Session) -> User:
    # 1. Session cookie set by the login page.
    user_id = request.session.get("uid")
    if user_id:
        user = db.get(User, user_id, options=[selectinload(User.groups)])  # groups now: role checks need no database
        token = session_token(user) if user else ""
        # SSO sessions end when an admin switches SSO off.
        if (
            token
            and hmac.compare_digest(str(request.session.get("pw") or ""), token)
            and (user.source == "local" or sso.load_settings(db)["enabled"])
        ):
            audit.signed_in_as(user.username)
            return user
    # 2. Basic auth header (scripts, curl).
    user = check_basic(request, db)
    if user:
        audit.signed_in_as(user.username)
        return user
    # No WWW-Authenticate header on purpose: it would make the browser show
    # its own popup instead of our login page.
    raise HTTPException(401, "Not signed in")


CurrentUser = Annotated[User, Depends(current_user)]


def require(role: str):
    """Dependency: the caller must have at least this role."""

    def dependency(user: CurrentUser) -> User:
        if ROLE_RANK[effective_role(user)] < ROLE_RANK[role]:
            raise HTTPException(403, f"This needs the '{role}' role")
        return user

    return dependency


# A route's signed-in user, with at least the named role: `user: TesterUser`.
ReaderUser = Annotated[User, Depends(require("reader"))]
TesterUser = Annotated[User, Depends(require("tester"))]
AdminUser = Annotated[User, Depends(require("admin"))]
