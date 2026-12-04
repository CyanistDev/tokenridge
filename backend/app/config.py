"""Settings read from environment variables."""

import os
import secrets
from pathlib import Path

# Folder for the SQLite file and the generated session secret.
DATA_DIR = Path(os.getenv("DATA_DIR", "./data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _sqlite_file() -> Path:
    """The SQLite file. Installs from before the rename keep theirs: its files get the new name once."""
    path = DATA_DIR / "tokenridge.db"
    old = DATA_DIR / "aibenchly.db"
    if old.exists() and not path.exists():
        for suffix in ("-wal", "-shm", ""):
            part = old.with_name(old.name + suffix)
            if part.exists():
                part.rename(path.with_name(path.name + suffix))
    return path


def _database_url() -> str:
    """SQLite by default. PostgreSQL when DATABASE_URL is set."""
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{_sqlite_file().as_posix()}"
    # Accept the common short forms and point them at the psycopg 3 driver.
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def _secret_key() -> str:
    """Key that signs the login cookie. Generated once and kept in DATA_DIR."""
    key = os.getenv("SECRET_KEY", "").strip()
    if key:
        return key
    key_file = DATA_DIR / "secret.key"
    if not key_file.exists():
        key_file.write_text(secrets.token_urlsafe(48))
    return key_file.read_text().strip()


def _encryption_key() -> tuple[str, bool]:
    """Key that encrypts stored API keys and the SSO client secret (see secret_box.py).

    It should come from ENCRYPTION_KEY in .env, so a copy of the data volume alone is not enough
    to read the secrets. If it is missing, a key is generated once in DATA_DIR so the app still
    works; the second value says so, and start-up logs a warning.
    """
    key = os.getenv("ENCRYPTION_KEY", "").strip()
    if key:
        return key, True
    from cryptography.fernet import Fernet

    key_file = DATA_DIR / "encryption.key"
    if not key_file.exists():
        key_file.write_text(Fernet.generate_key().decode())
    return key_file.read_text().strip(), False


# Release builds pass the public version number (Docker build argument APP_VERSION); development
# builds show the internal one, the same as frontend/package.json.
APP_VERSION = os.getenv("APP_VERSION", "").strip() or "0.3.0"
DATABASE_URL = _database_url()
ENCRYPTION_KEY, ENCRYPTION_KEY_FROM_ENV = _encryption_key()
SECRET_KEY = _secret_key()
SESSION_HOURS = int(os.getenv("SESSION_HOURS", "12"))


def env_flag(name: str) -> bool:
    """On for true / True / 1; anything else, or unset, is off."""
    return os.getenv(name, "").strip().lower() in ("true", "1")


# Set to "true" when the app is served over HTTPS so the cookie is HTTPS-only.
COOKIE_SECURE = env_flag("COOKIE_SECURE")

# The first admin account, made once when the app starts with no users at all. After that the database
# decides: changing these variables does nothing (passwords are changed in the app, on the Access page).
INITIAL_ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip() or "admin"
INITIAL_ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

# Shared sign-up token: while SECURE_AGENTS is off, any agent that has it can sign up. Empty = none.
AGENT_SIGNUP_TOKEN = os.getenv("AGENT_SIGNUP_TOKEN", "").strip()


def secure_agents_from_env() -> bool:
    """SECURE_AGENTS=true: agents sign up only with tokens made in Settings -> Agents. Off when unset."""
    return env_flag("SECURE_AGENTS")


SECURE_AGENTS = secure_agents_from_env()
