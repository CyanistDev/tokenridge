"""Single sign-on with OpenID Connect (OIDC). Local accounts always keep working.

Settings come from two places:
  1. the Access page in the UI (stored in the database), and
  2. environment variables (OIDC_ISSUER, ...).
A setting given as an environment variable wins and is shown as locked in the UI.

Sign-in flow:
  browser -> /api/auth/sso/login -> provider's sign-in page -> /api/auth/sso/callback
  The callback creates the user on first sign-in, and, when group sync is on, puts
  the user in exactly the app groups that are linked to the provider groups they
  are in (and takes them out of every other group).
"""

import logging
import os
import secrets
from urllib.parse import urlencode

from authlib.integrations.starlette_client import OAuth
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import secret_box, tls
from .db import AppSetting, CaCert, Group, SessionLocal, User, now

log = logging.getLogger("tokenridge.sso")
SETTINGS_KEY = "sso"

# setting -> (environment variable, default value)
FIELDS = {
    "enabled": ("OIDC_ENABLED", False),
    "issuer": ("OIDC_ISSUER", ""),  # e.g. https://login.example.com/realms/company
    "client_id": ("OIDC_CLIENT_ID", ""),
    "client_secret": ("OIDC_CLIENT_SECRET", ""),
    "scopes": ("OIDC_SCOPES", "openid profile email"),
    "username_claim": ("OIDC_USERNAME_CLAIM", "preferred_username"),
    "groups_claim": ("OIDC_GROUPS_CLAIM", "groups"),
    "sync_groups": ("OIDC_SYNC_GROUPS", True),
    "button_label": ("OIDC_BUTTON_LABEL", "Sign in with SSO"),
    "public_url": ("PUBLIC_URL", ""),  # e.g. https://tokenridge.example.com
}


def _env_value(name: str, default):
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return None
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return raw.strip()


def load_settings(db: Session) -> dict:
    """Effective settings: environment first, then the UI, then the defaults.
    The extra key "locked" lists the settings that come from the environment."""
    row = db.get(AppSetting, SETTINGS_KEY)
    stored = row.value if row else {}
    settings, locked = {}, []
    for key, (env_name, default) in FIELDS.items():
        env = _env_value(env_name, default)
        if env is not None:
            settings[key] = env
            locked.append(key)
        else:
            settings[key] = stored.get(key, default)
    # The client secret is stored encrypted (environment values are plain).
    if "client_secret" not in locked:
        settings["client_secret"] = secret_box.decrypt(settings["client_secret"], "The SSO client secret")
    settings["locked"] = locked
    return settings


def save_settings(db: Session, values: dict) -> None:
    """Store the settings edited in the UI. Locked (environment) settings are not stored.
    An empty client secret keeps the stored one."""
    row = db.get(AppSetting, SETTINGS_KEY)
    stored = dict(row.value) if row else {}
    for key, value in values.items():
        if key not in FIELDS or value is None:
            continue
        if key == "client_secret" and value == "":
            continue
        stored[key] = secret_box.encrypt(value) if key == "client_secret" else value
    if row:
        row.value = stored
    else:
        db.add(AppSetting(key=SETTINGS_KEY, value=stored))
    db.commit()


def public_settings(settings: dict) -> dict:
    """Settings for the admin UI: the client secret is never sent back."""
    out = {k: v for k, v in settings.items() if k != "client_secret"}
    out["has_client_secret"] = bool(settings["client_secret"])
    return out


def is_ready(settings: dict) -> bool:
    return bool(settings["enabled"] and settings["issuer"] and settings["client_id"])


def redirect_uri(settings: dict, request) -> str:
    """Address the provider sends the browser back to. Register it at the provider."""
    if settings["public_url"]:
        return settings["public_url"].rstrip("/") + "/api/auth/sso/callback"
    return str(request.url_for("sso_callback"))


def post_logout_uri(settings: dict, request) -> str:
    """Where the provider sends the browser after signing out: this app's start page (the login page).
    Register it at the provider as a post-logout redirect URI."""
    if settings["public_url"]:
        return settings["public_url"].rstrip("/") + "/"
    return str(request.base_url)


# ------------------------------------------------------------------ sign-out at the provider

# ID token of each SSO sign-in, kept in memory only and looked up by a random id stored in the
# session cookie (the token itself is too big for the cookie). Sent as "id_token_hint" so the
# provider signs the user out without asking. After a restart it is gone; the provider may then
# ask "Do you want to sign out?" once. Only the newest MAX_ID_TOKENS are kept.
_id_tokens: dict[str, str] = {}
MAX_ID_TOKENS = 1000


def remember_id_token(id_token: str | None) -> str | None:
    """Keep the ID token of a new SSO sign-in; returns the id to store in the session."""
    if not id_token:
        return None
    while len(_id_tokens) >= MAX_ID_TOKENS:
        _id_tokens.pop(next(iter(_id_tokens)))  # oldest first (dicts keep insertion order)
    sid = secrets.token_urlsafe(16)
    _id_tokens[sid] = id_token
    return sid


async def provider_logout_url(settings: dict, client, request, sid: str | None) -> str | None:
    """Address of the provider's sign-out page (OIDC "end_session_endpoint"), or None when the
    provider has none or cannot be reached; then only the TokenRidge session ends."""
    id_token = _id_tokens.pop(sid, None) if sid else None
    try:
        metadata = await client.load_server_metadata()
    except Exception as exc:
        log.warning("SSO sign-out: could not read the provider's settings: %s", exc)
        return None
    endpoint = metadata.get("end_session_endpoint")
    if not endpoint:
        return None
    params = {"client_id": settings["client_id"], "post_logout_redirect_uri": post_logout_uri(settings, request)}
    if id_token:
        params["id_token_hint"] = id_token
    return endpoint + ("&" if "?" in endpoint else "?") + urlencode(params)


# ------------------------------------------------------------------ OIDC client

_clients: dict[tuple, object] = {}


def ready_client() -> tuple[dict, object] | None:
    """The settings and OIDC client when SSO sign-in is set up, else None. Opens its own database
    session: the async SSO routes call it in a worker thread."""
    with SessionLocal() as db:
        settings = load_settings(db)
        return (settings, get_client(settings, db)) if is_ready(settings) else None


def sign_in_new_session(settings: dict, claims: dict) -> User:
    """sign_in in its own database session (called in a worker thread)."""
    with SessionLocal() as db:
        return sign_in(db, settings, claims)


def get_client(settings: dict, db: Session):
    """Authlib OIDC client for the current settings (rebuilt when they change)."""
    pems = tuple(db.scalars(select(CaCert.pem)))
    key = (settings["issuer"], settings["client_id"], settings["client_secret"], settings["scopes"], pems)
    if key not in _clients:
        _clients.clear()
        oauth = OAuth()
        oauth.register(
            "sso",
            client_id=settings["client_id"],
            client_secret=settings["client_secret"] or None,
            server_metadata_url=settings["issuer"].rstrip("/") + "/.well-known/openid-configuration",
            # The provider may use a company CA: trust the same CAs as for endpoints.
            client_kwargs={"scope": settings["scopes"], "verify": tls.verify_setting(True, list(pems))},
        )
        _clients[key] = oauth.sso
    return _clients[key]


def _claim(claims: dict, path: str):
    """Read a claim; a dotted path such as "realm_access.roles" reads nested values."""
    value = claims
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def groups_from_claims(claims: dict, claim_name: str) -> list[str]:
    """Group names from the token. Keycloak sends "/team-a"; the leading slash is removed."""
    value = _claim(claims, claim_name)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return sorted({str(group).strip().lstrip("/") for group in value if str(group).strip()})


class UsernameTaken(ValueError):
    """The provider's username belongs to a local account."""


def sign_in(db: Session, settings: dict, claims: dict) -> User:
    """Find or create the user for these token claims and sync their groups."""
    # 1. Who is it? The provider's subject id is stable even if the username changes.
    subject = f"{claims.get('iss', settings['issuer'])}|{claims['sub']}"
    username = str(_claim(claims, settings["username_claim"]) or claims.get("email") or claims["sub"])[:64]
    user = db.scalar(select(User).where(User.sso_subject == subject))
    if user is None:
        clash = db.scalar(select(User).where(User.username == username))
        if clash:
            raise UsernameTaken(
                f"The username '{username}' is already used by a local account. "
                "Ask an admin to rename or delete that account."
            )
        # New SSO users have no role of their own: access comes from groups.
        user = User(username=username, role="none", source="sso", sso_subject=subject, password_hash="")
        db.add(user)
    user.display_name = str(claims.get("name") or "")[:200]
    user.email = str(claims.get("email") or "")[:200]
    user.last_login_at = now()

    # 2. Groups. With sync on, membership mirrors the provider exactly.
    provider_groups = groups_from_claims(claims, settings["groups_claim"])
    user.sso_groups = provider_groups
    if settings["sync_groups"]:
        wanted = set(provider_groups)
        all_groups = db.scalars(select(Group)).all()
        user.groups = [g for g in all_groups if g.sso_group and g.sso_group.strip().lstrip("/") in wanted]
    db.commit()
    log.info(
        "SSO sign-in: %s, provider groups %s, app groups %s", username, provider_groups, [g.name for g in user.groups]
    )
    return user
