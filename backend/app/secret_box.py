"""Encryption of stored secrets: endpoint API keys and the SSO client secret.

Passwords are hashed (one way). These secrets cannot be: the app must send the real value to
the server. So they are encrypted with Fernet (AES-128-CBC + HMAC-SHA256, from the
`cryptography` package) using ENCRYPTION_KEY (see config.py), and stored as "enc:v1:<token>".

A copied database file alone is not enough to read them: the key from .env is needed too.
"""

import base64
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken

from . import config

log = logging.getLogger("tokenridge.secrets")
PREFIX = "enc:v1:"
# Stored values that could not be decrypted and were already logged (as hashes of the stored
# token, never the secret), so a list that is read every few seconds does not repeat the line.
_reported: set[str] = set()


KEY_MIN_LENGTH = 32


def build_fernet(key: str) -> Fernet:
    """Fernet for this key, or a plain error that says what is wrong (never the key itself).
    A Fernet key is used as it is (keys made before 2026-11-29); any other text of 32+ characters
    (`openssl rand -hex 32`) is turned into one with SHA-256."""
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        pass
    if len(key) < KEY_MIN_LENGTH:
        raise RuntimeError(
            f"ENCRYPTION_KEY in .env is too short: use at least {KEY_MIN_LENGTH} random characters, "
            "for example from: openssl rand -hex 32"
        )
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


_fernet = build_fernet(config.ENCRYPTION_KEY)


def is_encrypted(value: str | None) -> bool:
    return bool(value) and value.startswith(PREFIX)


def encrypt(value: str | None) -> str:
    """Plain text -> "enc:v1:<token>". Empty stays empty.

    Every value is encrypted, even one that itself starts with "enc:v1:" (a secret typed by
    someone could look like that). Only the start-up upgrade of older plain values skips
    values that are already stored encrypted; it checks that itself."""
    if not value:
        return ""
    return PREFIX + _fernet.encrypt(value.encode()).decode()


def can_decrypt(value: str | None) -> bool:
    """True when a stored "enc:v1:" value opens with the current ENCRYPTION_KEY."""
    if not is_encrypted(value):
        return False
    try:
        _fernet.decrypt(value[len(PREFIX) :].encode())
        return True
    except InvalidToken:
        return False


def decrypt(value: str | None, what: str = "a secret") -> str:
    """ "enc:v1:<token>" -> plain text. Plain text from older versions passes through.

    If the token cannot be read (ENCRYPTION_KEY changed or lost), the value counts as empty
    and the log says so once per stored value; the value itself is never logged.
    what=None: say nothing (the caller reports it, for example with the endpoint's name)."""
    if not is_encrypted(value):
        return value or ""
    try:
        return _fernet.decrypt(value[len(PREFIX) :].encode()).decode()
    except InvalidToken:
        fingerprint = hashlib.sha256(value.encode()).hexdigest()
        if what and fingerprint not in _reported:
            _reported.add(fingerprint)
            log.error("%s cannot be decrypted: was ENCRYPTION_KEY changed? Enter it again in the app.", what)
        return ""
