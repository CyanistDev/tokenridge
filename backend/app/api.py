"""REST API. Every route says which role it needs."""

import asyncio
import json
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from . import settings_store, config
from . import engines, exports, sso, storage, tls, vllm_metrics
from .auth import check_basic, current_user, effective_role, hash_password, require, session_token
from .db import (
    LABEL_MAX,
    NAME_MAX,
    CaCert,
    Endpoint,
    Group,
    PromptSet,
    Schedule,
    now,
    MetricSample,
    RequestResult,
    Run,
    Suite,
    User,
    get_db,
    iso,
)
from .runner import manager
from .scheduling import (
    clean_cron,
    fields_label,
    make_runs,
    next_time,
    next_times,
    preset_cron,
    resolve_prompts,
    schedule_cron,
    schedule_entries,
)

# Longest notes or description text, and longest URL (the usual browser limit).
TEXT_MAX = 500
URL_MAX = 2048

router = APIRouter(prefix="/api")


def commit(db: Session, what: str):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"A {what} with this name already exists")


# ------------------------------------------------------------------ auth


def me_out(user: User) -> dict:
    return {
        "username": user.username,
        "role": effective_role(user),
        "source": user.source,
        "display_name": user.display_name,
        "groups": [g.name for g in user.groups],
    }


@router.get("/auth/providers")
def sign_in_options(db: Session = Depends(get_db)):
    """For the login page (no sign-in needed): is SSO offered, and with which button text."""
    settings = sso.load_settings(db)
    return {"sso": sso.is_ready(settings), "sso_label": settings["button_label"]}


@router.post("/auth/login")
def login(request: Request, db: Session = Depends(get_db)):
    """Local account: send credentials as a Basic auth header; get a session cookie back."""
    user = check_basic(request, db)
    if not user:
        raise HTTPException(401, "Wrong username or password")
    request.session.update(uid=user.id, pw=session_token(user))
    user.last_login_at = now()
    db.commit()
    return me_out(user)


@router.get("/auth/sso/login")
async def sso_login(request: Request, db: Session = Depends(get_db)):
    """Start SSO sign-in: send the browser to the provider's sign-in page."""
    settings = sso.load_settings(db)
    if not sso.is_ready(settings):
        raise HTTPException(404, "SSO sign-in is not set up")
    try:
        client = sso.get_client(settings, db)
        return await client.authorize_redirect(request, sso.redirect_uri(settings, request))
    except Exception as exc:
        return RedirectResponse("/?sso_error=" + quote(f"Could not reach the SSO provider: {exc}"[:300]))


@router.get("/auth/sso/callback", name="sso_callback")
async def sso_callback(request: Request, db: Session = Depends(get_db)):
    """The provider sends the browser back here after sign-in."""
    settings = sso.load_settings(db)
    if not sso.is_ready(settings):
        raise HTTPException(404, "SSO sign-in is not set up")
    try:
        if request.query_params.get("error"):
            raise ValueError(request.query_params.get("error_description") or request.query_params["error"])
        client = sso.get_client(settings, db)
        token = await client.authorize_access_token(request)
        claims = dict(token.get("userinfo") or {})
        # Some providers only put groups in the userinfo answer, not in the ID token.
        if not sso.groups_from_claims(claims, settings["groups_claim"]):
            try:
                claims.update({k: v for k, v in (await client.userinfo(token=token)).items() if k not in claims})
            except Exception:
                pass
        user = sso.sign_in(db, settings, claims)
    except Exception as exc:
        return RedirectResponse("/?sso_error=" + quote(f"SSO sign-in failed: {exc}"[:300]))
    # "via" and "sso_sid" let Sign out also end the session at the provider.
    request.session.update(
        uid=user.id, pw=session_token(user), via="sso", sso_sid=sso.remember_id_token(token.get("id_token"))
    )
    return RedirectResponse("/")


@router.post("/auth/logout")
async def logout(request: Request, db: Session = Depends(get_db)):
    """End the TokenRidge session. For someone who signed in with SSO, also return the provider's
    sign-out address; the browser goes there, so the SSO button does not sign straight back in."""
    via_sso, sid = request.session.get("via") == "sso", request.session.get("sso_sid")
    request.session.clear()
    redirect = None
    if via_sso:
        settings = sso.load_settings(db)
        if sso.is_ready(settings):
            redirect = await sso.provider_logout_url(settings, db, request, sid)
    return {"ok": True, "redirect": redirect}


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return me_out(user)


# ------------------------------------------------------------------ users (admin)

PASSWORD_MIN = 8  # also used by set_password.py


class PasswordIn(BaseModel):
    password: str = Field(min_length=PASSWORD_MIN, max_length=200)


Role = Literal["none", "reader", "tester", "admin"]
GroupRole = Literal["reader", "tester", "admin"]


class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    password: str = Field(min_length=PASSWORD_MIN, max_length=200)
    role: Role = "reader"


class UserPatch(BaseModel):
    role: Role | None = None
    group_ids: list[int] | None = None


def user_out(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "source": user.source,
        "role": user.role,
        "effective_role": effective_role(user),
        "display_name": user.display_name,
        "email": user.email,
        "groups": [{"id": g.id, "name": g.name} for g in user.groups],
        "sso_groups": user.sso_groups or [],
        "last_login_at": iso(user.last_login_at),
    }


def groups_synced(db: Session, user: User) -> bool:
    """SSO users' groups are managed by the provider while group sync is on."""
    return user.source == "sso" and sso.load_settings(db)["sync_groups"]


@router.get("/users")
def list_users(db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.username))]


@router.post("/users")
def create_user(body: UserCreate, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    """Create a local account (SSO users are created by their first sign-in)."""
    user = User(username=body.username, role=body.role, source="local", password_hash=hash_password(body.password))
    db.add(user)
    commit(db, "user")
    return user_out(user)


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserPatch, db: Session = Depends(get_db), admin: User = Depends(require("admin"))):
    user = get_or_404(db, User, user_id)
    if body.role is not None:
        if (
            user.id == admin.id
            and body.role != "admin"
            and effective_role(user) == "admin"
            and not any(g.role == "admin" for g in user.groups)
        ):
            raise HTTPException(400, "You cannot take away your own admin role")
        user.role = body.role
    if body.group_ids is not None:
        if groups_synced(db, user):
            raise HTTPException(400, "This user's groups come from SSO. Turn off group sync to set them by hand.")
        user.groups = [get_or_404(db, Group, group_id) for group_id in body.group_ids]
    db.commit()
    return user_out(user)


@router.delete("/users/{user_id}")
def delete_user(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require("admin"))):
    user = get_or_404(db, User, user_id)
    if user.id == admin.id:
        raise HTTPException(400, "You cannot delete your own account")
    db.delete(user)
    db.commit()
    return {"ok": True}


@router.put("/users/{user_id}/password")
def set_password(
    user_id: int,
    body: PasswordIn,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require("admin")),
):
    user = get_or_404(db, User, user_id)
    if user.source != "local":
        raise HTTPException(400, "SSO users sign in with their provider and have no password here")
    user.password_hash = hash_password(body.password)
    db.commit()
    if user.id == admin.id and request.session.get("uid"):
        request.session["pw"] = session_token(user)  # keep the admin signed in
    return {"ok": True}


# ------------------------------------------------------------------ groups (admin)


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    role: GroupRole = "reader"
    sso_group: str = Field("", max_length=300)  # empty = not linked to SSO
    description: str = Field("", max_length=TEXT_MAX)
    member_ids: list[int] | None = None  # None = leave members as they are


def group_out(group: Group) -> dict:
    return {
        "id": group.id,
        "name": group.name,
        "role": group.role,
        "sso_group": group.sso_group,
        "description": group.description,
        "members": [{"id": u.id, "username": u.username, "source": u.source} for u in group.members],
    }


@router.get("/groups")
def list_groups(db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    return [group_out(g) for g in db.scalars(select(Group).order_by(Group.name))]


def _set_members(db: Session, group: Group, member_ids: list[int]):
    """Set members by hand. SSO users whose groups are synced keep their current state."""
    synced = sso.load_settings(db)["sync_groups"]
    wanted = {get_or_404(db, User, user_id) for user_id in member_ids}
    kept = [u for u in group.members if u.source == "sso" and synced]
    group.members = kept + [u for u in wanted if not (u.source == "sso" and synced)]


@router.post("/groups")
def create_group(body: GroupIn, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    group = Group(name=body.name, role=body.role, sso_group=body.sso_group.strip(), description=body.description)
    db.add(group)
    if body.member_ids:
        _set_members(db, group, body.member_ids)
    commit(db, "group")
    return group_out(group)


@router.put("/groups/{group_id}")
def update_group(group_id: int, body: GroupIn, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    group = get_or_404(db, Group, group_id)
    group.name, group.role, group.description = body.name, body.role, body.description
    group.sso_group = body.sso_group.strip()
    if body.member_ids is not None:
        _set_members(db, group, body.member_ids)
    commit(db, "group")
    return group_out(group)


@router.delete("/groups/{group_id}")
def delete_group(group_id: int, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    db.delete(get_or_404(db, Group, group_id))
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ settings: SSO (admin)


class SsoSettingsIn(BaseModel):
    enabled: bool | None = None
    issuer: str | None = None
    client_id: str | None = None
    client_secret: str | None = None  # empty or missing = keep the stored secret
    scopes: str | None = None
    username_claim: str | None = None
    groups_claim: str | None = None
    sync_groups: bool | None = None
    button_label: str | None = None
    public_url: str | None = None

    @field_validator("issuer", "public_url")
    @classmethod
    def http_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip().rstrip("/")
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return value


@router.get("/settings/sso")
def get_sso_settings(request: Request, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    settings = sso.load_settings(db)
    return {
        **sso.public_settings(settings),
        "redirect_uri": sso.redirect_uri(settings, request),
        "post_logout_uri": sso.post_logout_uri(settings, request),
    }


@router.put("/settings/sso")
def put_sso_settings(
    body: SsoSettingsIn, request: Request, db: Session = Depends(get_db), _: User = Depends(require("admin"))
):
    values = body.model_dump(exclude_none=True)
    settings = sso.load_settings(db)
    locked = [key for key in values if key in settings["locked"]]
    for key in locked:
        values.pop(key)  # environment variables win; the UI cannot change them
    sso.save_settings(db, values)
    settings = sso.load_settings(db)
    if settings["enabled"] and not (settings["issuer"] and settings["client_id"]):
        raise HTTPException(400, "Saved, but SSO stays off until the issuer URL and client ID are filled in")
    return {
        **sso.public_settings(settings),
        "redirect_uri": sso.redirect_uri(settings, request),
        "post_logout_uri": sso.post_logout_uri(settings, request),
    }


@router.post("/settings/sso/test")
async def test_sso_settings(db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    """Check that the provider's discovery document can be read with the current settings."""
    settings = sso.load_settings(db)
    if not settings["issuer"]:
        raise HTTPException(400, "Fill in the issuer URL first")
    url = settings["issuer"].rstrip("/") + "/.well-known/openid-configuration"
    verify = tls.verify_setting(True, list(db.scalars(select(CaCert.pem))))
    try:
        async with httpx.AsyncClient(verify=verify, timeout=10) as client:
            response = await client.get(url)
        response.raise_for_status()
        doc = response.json()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400], "url": url}
    return {
        "ok": True,
        "url": url,
        "issuer": doc.get("issuer"),
        "authorization_endpoint": doc.get("authorization_endpoint"),
        "claims_supported": doc.get("claims_supported") or [],
    }


# ------------------------------------------------------------------ settings: trusted CAs (admin)


class CaCertIn(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    pem: str = Field(min_length=1, max_length=200_000)


def ca_out(cert: CaCert) -> dict:
    return {"id": cert.id, "name": cert.name, "created_at": iso(cert.created_at), **tls.describe_pem(cert.pem)}


@router.get("/settings/ca-certs")
def list_ca_certs(db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    return [ca_out(c) for c in db.scalars(select(CaCert).order_by(CaCert.name))]


@router.post("/settings/ca-certs")
def add_ca_cert(body: CaCertIn, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    pem = body.pem.strip()
    try:
        tls.describe_pem(pem)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    cert = CaCert(name=body.name, pem=pem)
    db.add(cert)
    commit(db, "certificate")
    return ca_out(cert)


@router.delete("/settings/ca-certs/{cert_id}")
def delete_ca_cert(cert_id: int, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    db.delete(get_or_404(db, CaCert, cert_id))
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ endpoints


class EndpointIn(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    base_url: str = Field(min_length=1, max_length=URL_MAX)
    api_key: str | None = Field(None, max_length=2000)  # None on update = keep the stored key
    model: str = Field("", max_length=300)
    metrics_url: str = Field("", max_length=URL_MAX)
    tls_verify: bool = True  # False = do not check the HTTPS certificate
    notes: str = Field("", max_length=TEXT_MAX)
    ai_default: bool = False  # chosen when an AI assistant chat starts (one endpoint at a time)
    ai_only: bool = False  # used only by the AI assistant, not offered for test runs

    @field_validator("base_url", "metrics_url")
    @classmethod
    def http_only(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return value


def endpoint_out(e: Endpoint) -> dict:
    # The API key is never sent back to the browser.
    return {
        "id": e.id,
        "name": e.name,
        "base_url": e.base_url,
        "model": e.model,
        "metrics_url": e.metrics_url,
        "effective_metrics_url": e.metrics_url or vllm_metrics.default_metrics_url(e.base_url),
        "has_api_key": bool(e.api_key),
        "tls_verify": e.tls_verify,
        "notes": e.notes,
        "ai_default": bool(e.ai_default),
        "ai_only": bool(e.ai_only),
        "created_at": iso(e.created_at),
    }


def keep_one_ai_default(db: Session, endpoint: Endpoint):
    """Only one endpoint is the assistant's default: marking one unmarks the others."""
    if endpoint.ai_default:
        for other in db.scalars(select(Endpoint).where(Endpoint.ai_default, Endpoint.id != endpoint.id)):
            other.ai_default = False


def get_or_404(db: Session, model, item_id: int):
    item = db.get(model, item_id)
    if not item:
        raise HTTPException(404, f"{model.__name__} not found")
    return item


@router.get("/endpoints")
def list_endpoints(db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    return [endpoint_out(e) for e in db.scalars(select(Endpoint).order_by(Endpoint.name))]


@router.post("/endpoints")
def create_endpoint(body: EndpointIn, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    endpoint = Endpoint(**body.model_dump(exclude={"api_key"}), api_key=body.api_key or "")
    db.add(endpoint)
    db.flush()
    keep_one_ai_default(db, endpoint)
    commit(db, "endpoint")
    return endpoint_out(endpoint)


@router.put("/endpoints/{endpoint_id}")
def update_endpoint(
    endpoint_id: int, body: EndpointIn, db: Session = Depends(get_db), _: User = Depends(require("tester"))
):
    endpoint = get_or_404(db, Endpoint, endpoint_id)
    for key, value in body.model_dump(exclude={"api_key"}).items():
        setattr(endpoint, key, value)
    if body.api_key is not None:
        endpoint.api_key = body.api_key
    keep_one_ai_default(db, endpoint)
    commit(db, "endpoint")
    return endpoint_out(endpoint)


@router.delete("/endpoints/{endpoint_id}")
def delete_endpoint(endpoint_id: int, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    db.delete(get_or_404(db, Endpoint, endpoint_id))
    db.commit()
    return {"ok": True}


@router.post("/endpoints/{endpoint_id}/test")
def test_endpoint(endpoint_id: int, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    """Three checks: 1. the API lists its models, 2. a tiny chat completion answers,
    3. the metrics page can be read."""
    endpoint = get_or_404(db, Endpoint, endpoint_id)
    headers = {"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else {}
    verify = tls.verify_setting(endpoint.tls_verify, list(db.scalars(select(CaCert.pem))))
    result = {
        "ok": False,
        "models": [],
        "error": "",
        "chat_ok": False,
        "chat_ms": None,
        "chat_model": "",
        "chat_reply": "",
        "chat_error": "",
        "metrics_ok": False,
        "metrics_count": 0,
        "metrics_error": "",
    }

    def short(exc: Exception) -> str:
        return f"{type(exc).__name__}: {exc}"[:300]

    # 1. Model list.
    try:
        response = httpx.get(endpoint.base_url + "/models", headers=headers, timeout=10, verify=verify)
        response.raise_for_status()
        result["models"] = [m["id"] for m in response.json().get("data", [])]
        result["ok"] = True
    except Exception as exc:
        result["error"] = short(exc)

    # 2. A very small chat completion with the endpoint's model (or the first one listed).
    model = endpoint.model or (result["models"][0] if result["models"] else "")
    result["chat_model"] = model
    if not model:
        result["chat_error"] = "No model: set a model name on the endpoint"
    else:
        body = {
            "model": model,
            "max_tokens": 8,
            "temperature": 0,
            "messages": [{"role": "user", "content": "Reply with the single word OK."}],
        }
        try:
            started = time.perf_counter()
            response = httpx.post(
                endpoint.base_url + "/chat/completions", json=body, headers=headers, timeout=30, verify=verify
            )
            result["chat_ms"] = round((time.perf_counter() - started) * 1000)
            if response.status_code != 200:
                result["chat_error"] = f"HTTP {response.status_code}: {response.text[:250]}"
            else:
                message = (response.json().get("choices") or [{}])[0].get("message") or {}
                text = message.get("content") or message.get("reasoning_content") or ""
                result["chat_reply"] = " ".join(text.split())[:60]
                result["chat_ok"] = True
        except Exception as exc:
            result["chat_error"] = short(exc)

    # 3. Metrics page.
    url = endpoint.metrics_url or vllm_metrics.default_metrics_url(endpoint.base_url)
    try:
        response = httpx.get(url, headers=headers, timeout=10, verify=verify)
        if response.status_code == 200:
            snapshot = vllm_metrics.parse(response.text)
            result["metrics_count"] = sum(len(snapshot[group]) for group in snapshot)
            result["metrics_ok"] = result["metrics_count"] > 0
            if not result["metrics_ok"]:
                result["metrics_error"] = "The page has no vLLM-style metrics"
        else:
            result["metrics_error"] = f"HTTP {response.status_code}"
    except Exception as exc:
        result["metrics_error"] = short(exc)
    return result


@router.get("/endpoints/{endpoint_id}/server-metrics")
def endpoint_server_metrics(endpoint_id: int, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    """Every metric the endpoint's /metrics page offers, so a suite can record it."""
    endpoint = get_or_404(db, Endpoint, endpoint_id)
    headers = {"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else {}
    verify = tls.verify_setting(endpoint.tls_verify, list(db.scalars(select(CaCert.pem))))
    url = endpoint.metrics_url or vllm_metrics.default_metrics_url(endpoint.base_url)
    try:
        response = httpx.get(url, headers=headers, timeout=10, verify=verify)
        response.raise_for_status()
    except Exception as exc:
        raise HTTPException(502, f"Could not read {url}: {type(exc).__name__}: {exc}"[:300])
    snapshot = vllm_metrics.parse(response.text)
    kinds = {"counters": "counter", "gauges": "gauge", "histograms": "histogram"}
    return [{"name": name, "kind": kinds[group]} for group in kinds for name in sorted(snapshot[group])]


@router.get("/server-metrics")
def server_metric_catalog(_: User = Depends(require("reader"))):
    """vLLM metrics the app knows, with explanations and which are on by default."""
    return vllm_metrics.catalog()


# ------------------------------------------------------------------ prompt sets

# Request fields added to every request (extra_body): at most this much JSON.
EXTRA_BODY_MAX = 100_000
# Longest prompt: 1,000,000 characters, about 250,000 tokens (long-context tests).
PROMPT_MAX = 1_000_000
SET_PROMPTS_MAX = 5000  # prompts in one set
SET_CHARS_MAX = 20_000_000  # all prompts of one set together


class PromptSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    description: str = Field("", max_length=TEXT_MAX)
    prompts: list[str] = Field(min_length=1, max_length=SET_PROMPTS_MAX)

    @field_validator("prompts")
    @classmethod
    def valid_prompts(cls, value: list[str]) -> list[str]:
        # 1. Empty boxes are dropped; at least one prompt must stay.
        value = [p.strip() for p in value if p.strip()]
        if not value:
            raise ValueError("a prompt set needs at least one prompt")
        # 2. Size limits, per prompt and for the whole set.
        for number, prompt in enumerate(value, 1):
            if len(prompt) > PROMPT_MAX:
                raise ValueError(f"prompt {number} is longer than {PROMPT_MAX:,} characters")
        if sum(len(p) for p in value) > SET_CHARS_MAX:
            raise ValueError(f"all prompts together are longer than {SET_CHARS_MAX:,} characters")
        return value


def set_out(s: PromptSet, used_by: list[dict], full: bool = False) -> dict:
    """A prompt set. Lists get the count, total size and a preview of the first prompt; the
    prompts themselves (each up to a million characters) only come with full=True."""
    prompts = s.prompts or []
    out = {
        "id": s.id,
        "name": s.name,
        "description": s.description,
        "source": s.source or "",
        "locked": bool(s.locked),
        "count": len(prompts),
        "characters": sum(len(p) for p in prompts),
        "preview": (prompts[0] if prompts else "")[:300],
        "created_by": s.created_by,
        "created_at": iso(s.created_at),
        "updated_at": iso(s.updated_at),
        "used_by": used_by,
    }
    if full:
        out["prompts"] = prompts
    return out


def editable_set(db: Session, set_id: int) -> PromptSet:
    """A set that may be changed: built-in sets are locked."""
    prompt_set = get_or_404(db, PromptSet, set_id)
    if prompt_set.locked:
        raise HTTPException(
            403, "Built-in prompt sets cannot be changed or deleted. Clone it to get a copy you can edit."
        )
    return prompt_set


def suites_using(db: Session) -> dict[int, list[dict]]:
    """prompt set id -> the suites that use it, as {"id", "name"} (lists link to them by id)."""
    usage: dict[int, list[dict]] = {}
    for suite in db.scalars(select(Suite).order_by(Suite.id)):
        if suite.config.get("prompt_source") == "saved":
            for set_id in suite.config.get("prompt_set_ids") or []:
                usage.setdefault(set_id, []).append({"id": suite.id, "name": suite.name})
    return usage


@router.get("/prompt-sets")
def list_prompt_sets(db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    # Built-in sets first, then the user's own sets by name.
    usage = suites_using(db)
    rows = db.scalars(select(PromptSet).order_by(PromptSet.locked, PromptSet.name)).all()
    return [set_out(s, usage.get(s.id, [])) for s in rows]


@router.get("/prompt-sets/{set_id}")
def get_prompt_set(set_id: int, db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    """One set with all its prompts."""
    return set_out(get_or_404(db, PromptSet, set_id), suites_using(db).get(set_id, []), full=True)


@router.post("/prompt-sets")
def create_prompt_set(body: PromptSetIn, db: Session = Depends(get_db), user: User = Depends(require("tester"))):
    prompt_set = PromptSet(name=body.name, description=body.description, prompts=body.prompts, created_by=user.username)
    db.add(prompt_set)
    commit(db, "prompt set")
    return set_out(prompt_set, [], full=True)


@router.put("/prompt-sets/{set_id}")
def update_prompt_set(
    set_id: int, body: PromptSetIn, db: Session = Depends(get_db), _: User = Depends(require("tester"))
):
    """Suites that use this set get the new prompts for their next runs; past runs keep theirs."""
    prompt_set = editable_set(db, set_id)
    prompt_set.name, prompt_set.description, prompt_set.prompts = body.name, body.description, body.prompts
    commit(db, "prompt set")
    return set_out(prompt_set, suites_using(db).get(prompt_set.id, []), full=True)


@router.post("/prompt-sets/{set_id}/clone")
def clone_prompt_set(set_id: int, db: Session = Depends(get_db), user: User = Depends(require("tester"))):
    """An editable copy of any set (built-in or not): "<name> (copy)", "(copy 2)"..."""
    source = get_or_404(db, PromptSet, set_id)
    taken = set(db.scalars(select(PromptSet.name)))
    number, name = 1, f"{source.name[: NAME_MAX - 7].rstrip()} (copy)"  # stays within the name limit
    while name in taken:
        number += 1
        suffix = f" (copy {number})"
        name = source.name[: NAME_MAX - len(suffix)].rstrip() + suffix
    copy = PromptSet(
        name=name, description=source.description, prompts=list(source.prompts or []), created_by=user.username
    )
    db.add(copy)
    commit(db, "prompt set")
    return set_out(copy, [], full=True)


@router.delete("/prompt-sets/{set_id}")
def delete_prompt_set(set_id: int, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    prompt_set = editable_set(db, set_id)
    used_by = suites_using(db).get(set_id, [])
    if used_by:
        raise HTTPException(
            409, f"Used by suite(s): {', '.join(u['name'] for u in used_by)}. Remove it from them first."
        )
    db.delete(prompt_set)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ suites


class GuideLLMOptions(BaseModel):
    """Options only GuideLLM has."""

    warmup_fraction: float = Field(0.0, ge=0, le=0.5)  # share of each stage left out of the statistics
    cooldown_fraction: float = Field(0.0, ge=0, le=0.5)
    http2: bool = True


class AIPerfOptions(BaseModel):
    """Options only AIPerf has."""

    request_rate: float = Field(0.0, ge=0, le=100000)  # 0 = no rate limit, concurrency only
    arrival_pattern: Literal["constant", "poisson"] = "constant"
    workers_max: int = Field(0, ge=0, le=256)  # 0 = let AIPerf decide
    use_server_token_count: bool = True  # False = AIPerf tokenizes itself
    tokenizer: str = ""  # HuggingFace id, needed when the line above is off


class ServerMetricsOptions(BaseModel):
    """Which vLLM /metrics values to record during a run, and how often to read them."""

    enabled: bool = False  # off by default
    interval_s: float = Field(1.0, ge=0.2, le=60)  # how often /metrics is read during a stage
    metrics: list[str] = Field(default_factory=lambda: list(vllm_metrics.DEFAULT_METRICS), max_length=300)

    @field_validator("metrics")
    @classmethod
    def clean_names(cls, value: list[str]) -> list[str]:
        return sorted({name.strip() for name in value if name.strip()})


CACHE_COUNT_MAX = 100_000  # biggest "Unique prompt counts to test" value


class SuiteConfig(BaseModel):
    engine: Literal["guidellm", "aiperf"] = "guidellm"
    guidellm: GuideLLMOptions = GuideLLMOptions()
    aiperf: AIPerfOptions = AIPerfOptions()
    api_mode: Literal["chat", "completions"] = "chat"
    system_prompt: str = Field("", max_length=PROMPT_MAX)
    # custom = the prompts typed into the suite; saved = prompts from the Prompts tab (by id)
    prompt_source: Literal["custom", "saved"] = "custom"
    prompt_set_ids: list[int] = Field(default_factory=list, max_length=100)  # saved = these prompt sets, in order
    prompts: list[str] = Field(default_factory=list, max_length=500)
    max_tokens: int = Field(128, ge=1, le=32768)
    temperature: float = Field(0.0, ge=0, le=2)
    concurrency_levels: list[int] = Field([1, 2, 4, 8], min_length=1, max_length=20)
    # prompts = each prompt once; per_stream = each prompt once per concurrent request
    # (prompts x concurrency); requests = a fixed number; duration = a fixed time.
    load_mode: Literal["prompts", "per_stream", "requests", "duration"] = "prompts"
    requests_per_level: int = Field(20, ge=1, le=100000)  # used when load_mode = requests
    # A fixed number as a concurrency multiplier: each level sends factor x its concurrency,
    # at least requests_min (engines.requests_for_level). None = the number was typed in
    # (Custom, requests_per_level), as in suites saved before this existed.
    requests_factor: float | None = Field(None, ge=0.1, le=1000)
    # The multiplier never gives fewer than this; None = the number of prompts (the default).
    requests_min: int | None = Field(None, ge=1, le=100000)
    duration_seconds: int = Field(30, ge=1, le=3600)  # used when load_mode = duration
    # Fixed time, when the time is up: "finish" = running requests finish or time out (AIPerf
    # waits up to the request timeout), "cancel" = they are cancelled and left out of the
    # results. GuideLLM always cancels (engines.duration_end).
    duration_end: Literal["finish", "cancel"] = "finish"
    repetitions: int = Field(3, ge=1, le=50)
    warmup_requests: int = Field(5, ge=0, le=100)  # default 5
    request_timeout_s: float = Field(120, ge=1, le=3600)
    vllm: ServerMetricsOptions = ServerMetricsOptions()
    cooldown_s: float = Field(1.0, ge=0, le=300)
    extra_body: dict = {}  # merged into every request
    # Avoid prefix-cache hits: a random tag before each prompt, so no two requests of a stage
    # share their beginning (engines.tagged_prompts). Off for suites saved before it existed;
    # new suites get it from Settings -> Suite defaults (on).
    unique_prompts: bool = False
    # With unique_prompts: "Each level and repetition has different tags": new tags for every
    # level of every repetition (every stage), not only every repetition, so no stage can hit the
    # cache with another stage's prompts. Off for suites saved before it existed.
    tags_per_level: bool = False
    # Fixed time with unique tags: tagged prompts per stream per second at the highest level.
    tags_per_stream_second: float = Field(2.0, ge=0.1, le=100)
    # "Randomized prompt order for each level and repetition": every stage sends the prompts in a
    # new random order (engines.stage_order). Off for suites saved before it existed; new suites
    # get it from Settings -> Suite defaults (on).
    random_order: bool = False
    # Load type: "concurrency" = the levels above (every suite saved before
    # this existed); "kv_cache" = "KV cache filling": each count of unique prompts is sent once per
    # repetition with the same tags, count first, to show when the prefix cache stops holding them
    # (engines.stage_plan, engines.cache_stage_config). The other type's fields are kept.
    load_type: Literal["concurrency", "kv_cache"] = "concurrency"
    cache_counts: list[int] = Field([10, 20, 50, 100, 1000], min_length=1, max_length=20)
    cache_concurrency: int = Field(1, ge=1, le=10000)

    @field_validator("cache_counts")
    @classmethod
    def valid_counts(cls, value: list[int]) -> list[int]:
        if any(count < 1 or count > CACHE_COUNT_MAX for count in value):
            raise ValueError(f"unique prompt counts must be between 1 and {CACHE_COUNT_MAX:,}")
        return sorted(set(value))

    @model_validator(mode="after")
    def cache_test_repeats(self):
        # Repetition 1 is cold (it fills the cache); only repetitions 2+ show whether it held.
        if self.load_type == "kv_cache" and self.repetitions < 2:
            raise ValueError("KV cache filling needs at least 2 repetitions (1 cold, 1 or more warm)")
        return self

    @field_validator("prompts")
    @classmethod
    def no_blank_prompts(cls, value: list[str]) -> list[str]:
        value = [p.strip() for p in value if p.strip()]
        if any(len(p) > PROMPT_MAX for p in value):
            raise ValueError(f"a prompt is longer than {PROMPT_MAX:,} characters")
        return value

    @field_validator("extra_body")
    @classmethod
    def small_extra_body(cls, value: dict) -> dict:
        if len(json.dumps(value)) > EXTRA_BODY_MAX:
            raise ValueError(f"request fields are longer than {EXTRA_BODY_MAX:,} characters")
        return value

    @model_validator(mode="after")
    def some_prompts(self):
        if sum(len(p) for p in self.prompts) > SET_CHARS_MAX:
            raise ValueError(f"the prompts are longer than {SET_CHARS_MAX:,} characters together")
        if self.prompt_source == "custom" and not self.prompts:
            raise ValueError("at least one prompt is needed")
        if self.prompt_source == "saved" and not self.prompt_set_ids:
            raise ValueError("choose at least one prompt set")
        return self

    @field_validator("concurrency_levels")
    @classmethod
    def valid_levels(cls, value: list[int]) -> list[int]:
        if any(level < 1 or level > 10000 for level in value):
            raise ValueError("concurrency must be between 1 and 10000")
        return sorted(set(value))


class SuiteDefaultsIn(BaseModel):
    """Starting values of the "New suite" form (Settings -> Suite defaults)."""

    engine: Literal["guidellm", "aiperf"]
    max_tokens: int = Field(ge=1, le=32768)
    concurrency_levels: list[int] = Field(min_length=1, max_length=20)
    repetitions: int = Field(ge=1, le=50)
    vllm: ServerMetricsOptions
    unique_prompts: bool = True
    tags_per_level: bool = True
    random_order: bool = True

    _levels = field_validator("concurrency_levels")(SuiteConfig.valid_levels.__func__)


@router.get("/settings/suite-defaults")
def get_suite_defaults(db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    return settings_store.get_setting(db, "suite_defaults")


@router.put("/settings/suite-defaults")
def put_suite_defaults(body: SuiteDefaultsIn, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    return settings_store.save_setting(db, "suite_defaults", body.model_dump())


class StorageIn(BaseModel):
    keep_details_days: int = Field(ge=0, le=3650)  # 0 = keep forever


def storage_out(db: Session) -> dict:
    return {
        **settings_store.get_setting(db, "storage"),
        "database": "sqlite" if config.DATABASE_URL.startswith("sqlite") else "postgresql",
        "database_size_bytes": storage.database_size_bytes(db),
        "counts": storage.detail_counts(db),
    }


@router.get("/settings/storage")
def get_storage(db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    return storage_out(db)


@router.put("/settings/storage")
def put_storage(body: StorageIn, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    settings_store.save_setting(db, "storage", body.model_dump())
    return storage_out(db)


@router.get("/settings/storage/old-runs")
def list_old_runs(db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    """Runs that "Delete old runs now" would delete: finished more than the saved number of days ago."""
    days = settings_store.get_setting(db, "storage")["keep_details_days"]
    return [
        {"id": r.id, "name": r.name, "status": r.status, "finished_at": iso(r.finished_at)}
        for r in storage.old_runs(db, days, now())
    ]


class DeleteRunsIn(BaseModel):
    ids: list[int] = Field(max_length=100_000)


@router.post("/settings/storage/delete-old-runs")
def delete_old_runs(body: DeleteRunsIn, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    """Delete the runs the admin confirmed in the list. Only runs that are still old are deleted,
    so a run that changed since the list was shown is left alone."""
    days = settings_store.get_setting(db, "storage")["keep_details_days"]
    old = {r.id for r in storage.old_runs(db, days, now())}
    return {"deleted": storage.delete_runs(db, [i for i in body.ids if i in old])}


class PausesIn(BaseModel):
    """ "Pause after" in a run set: the longest wait for Continue, and what happens after it."""

    max_wait_minutes: int = Field(ge=1, le=1440)
    when_over: Literal["continue", "cancel"]


@router.get("/settings/pauses")
def get_pause_settings(db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    return settings_store.get_setting(db, "pauses")  # the New run window shows the maximum wait


@router.put("/settings/pauses")
def put_pause_settings(body: PausesIn, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    return settings_store.save_setting(db, "pauses", body.model_dump())


class PlannedTestsIn(BaseModel):
    """What to do with a planned test that was due while the app was off."""

    missed: Literal["start", "wait", "skip"]
    wait_minutes: int = Field(ge=1, le=120)


@router.get("/settings/planned-tests")
def get_planned_settings(db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    return settings_store.get_setting(db, "planned_tests")


@router.put("/settings/planned-tests")
def put_planned_settings(body: PlannedTestsIn, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    return settings_store.save_setting(db, "planned_tests", body.model_dump())


class SuiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    description: str = Field("", max_length=TEXT_MAX)
    config: SuiteConfig


def suite_out(s: Suite, db: Session) -> dict:
    # Saved prompts are shown with their current text.
    return {
        "id": s.id,
        "name": s.name,
        "description": s.description,
        "locked": bool(s.locked),
        "config": resolve_prompts(db, s.config),
        "created_by": s.created_by,
        "created_at": iso(s.created_at),
        "updated_at": iso(s.updated_at),
    }


def suite_config(body_config: "SuiteConfig", db: Session) -> dict:
    """Config to store. For prompt sets, every set must exist."""
    config = body_config.model_dump()
    if config["prompt_source"] == "saved":
        found = set(db.scalars(select(PromptSet.id).where(PromptSet.id.in_(config["prompt_set_ids"]))))
        missing = [i for i in config["prompt_set_ids"] if i not in found]
        if missing:
            raise HTTPException(400, f"Prompt set(s) {missing} no longer exist")
        config = resolve_prompts(db, config)
    return config


@router.get("/engines")
def list_engines(_: User = Depends(require("reader"))):
    """Installed benchmark engines and their versions."""
    return [
        {"id": key, "label": label, "version": engines.engine_version(key)}
        for key, label in engines.ENGINE_LABELS.items()
    ]


@router.get("/suites")
def list_suites(db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    # The user's suites by name, then the built-in ones.
    return [suite_out(s, db) for s in db.scalars(select(Suite).order_by(Suite.locked, Suite.name))]


def editable_suite(db: Session, suite_id: int) -> Suite:
    """A suite that may be changed: built-in suites are locked."""
    suite = get_or_404(db, Suite, suite_id)
    if suite.locked:
        raise HTTPException(
            403, "Built-in test suites cannot be changed or deleted. Clone it to get a copy you can edit."
        )
    return suite


@router.post("/suites/{suite_id}/clone")
def clone_suite(suite_id: int, db: Session = Depends(get_db), user: User = Depends(require("tester"))):
    """An editable copy of any suite: "<name> (copy)", "(copy 2)"..., within the name limit."""
    source = get_or_404(db, Suite, suite_id)
    taken = set(db.scalars(select(Suite.name)))
    number = 1
    while True:
        suffix = " (copy)" if number == 1 else f" (copy {number})"
        name = source.name[: NAME_MAX - len(suffix)].rstrip() + suffix
        if name not in taken:
            break
        number += 1
    copy = Suite(name=name, description=source.description, config=dict(source.config), created_by=user.username)
    db.add(copy)
    commit(db, "suite")
    return suite_out(copy, db)


@router.post("/suites")
def create_suite(body: SuiteIn, db: Session = Depends(get_db), user: User = Depends(require("tester"))):
    suite = Suite(
        name=body.name, description=body.description, config=suite_config(body.config, db), created_by=user.username
    )
    db.add(suite)
    commit(db, "suite")
    return suite_out(suite, db)


@router.put("/suites/{suite_id}")
def update_suite(suite_id: int, body: SuiteIn, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    suite = editable_suite(db, suite_id)
    suite.name, suite.description, suite.config = body.name, body.description, suite_config(body.config, db)
    commit(db, "suite")
    return suite_out(suite, db)


class CommandPreviewIn(BaseModel):
    config: SuiteConfig
    endpoint_id: int | None = None  # None = placeholders instead of a real server
    concurrency: int = Field(1, ge=1, le=CACHE_COUNT_MAX)  # the level: a concurrency, or a count of unique prompts
    repetition: int = Field(1, ge=1, le=50)  # Download: which repetition's file


def attachment(filename: str) -> dict:
    """Download header that also works for names with letters such as ı or ş, which HTTP headers can't
    carry as they are: a plain ASCII name for old browsers and the real name as filename* (RFC 6266)."""
    plain = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()
    plain = re.sub(r"[^A-Za-z0-9._-]", "_", plain) or "download"
    return {"Content-Disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename)}"}


def prompt_file_response(engine: str, config: dict, concurrency: int, repetition: int) -> Response:
    """prompts.jsonl of one level and repetition as a download: real tags and the random order,
    made in memory now and never saved; the same settings and choice always give the same file."""
    level = f"{concurrency}-unique" if engines.is_cache_test(config) else f"level-{concurrency}"
    name = f"prompts-{level}-repetition-{repetition}.jsonl"
    return Response(
        engines.stage_file(engine, config, concurrency, repetition),
        media_type="application/jsonl",
        headers=attachment(name),
    )


@router.post("/suites/command-file")
def suite_command_file(body: CommandPreviewIn, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    """The whole prompts.jsonl of one level and repetition for these settings (Show command)."""
    config = suite_config(body.config, db)
    return prompt_file_response(config["engine"], config, body.concurrency, body.repetition)


@router.post("/suites/command-preview")
def suite_command_preview(body: CommandPreviewIn, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    """The exact engine command and files these suite settings give, to run by hand."""
    config = suite_config(body.config, db)
    if body.endpoint_id:
        endpoint = get_or_404(db, Endpoint, body.endpoint_id)
        base_url, model, api_key = endpoint.base_url, endpoint.model or "YOUR_MODEL", endpoint.api_key
    else:
        base_url, model, api_key = "http://YOUR_SERVER:8000/v1", "YOUR_MODEL", "YOUR_API_KEY"
    # A plain def runs in a worker thread, so a big prompt file does not stall other requests.
    return asyncio.run(
        engines.preview_command(config["engine"], config, model, base_url, api_key, body.concurrency, body.repetition)
    )


@router.delete("/suites/{suite_id}")
def delete_suite(suite_id: int, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    db.delete(editable_suite(db, suite_id))
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ runs


class RunEntry(BaseModel):
    """One line of the endpoint list: an endpoint, an optional name, and request fields (kwargs)
    added on top of the suite's. The same endpoint may be added several times."""

    endpoint_id: int
    name: str = Field("", max_length=LABEL_MAX)
    fields: dict = {}
    pause_after: bool = False  # the set waits for Continue after this line's run (not the last line)
    pause_minutes: int | None = Field(None, ge=1, le=1440)  # that pause's wait; None = Settings -> Pauses
    pause_name: str = Field("", max_length=LABEL_MAX)  # that pause's name ("" = "Pause")
    continue_on_failure: bool = False  # off: when this run fails, the rest of the set is not run


class RunCreate(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    suite_id: int
    # The endpoint list, one run per entry, in order. At most 8, because Compare shows up to 8 runs.
    entries: list[RunEntry] = Field(default=[], max_length=8)
    endpoint_ids: list[int] = []  # older form: one plain entry per endpoint
    model: str = Field("", max_length=300)  # blank = the endpoint's default model
    notes: str = Field("", max_length=TEXT_MAX)

    @model_validator(mode="after")
    def need_entries(self):
        if not self.entries:
            self.entries = [RunEntry(endpoint_id=i) for i in self.endpoint_ids]
        if not self.entries:
            raise ValueError("Add at least one endpoint")
        if len(self.entries) > 8:
            raise ValueError("At most 8 endpoints per run")
        return self


def test_endpoint_or_400(db: Session, endpoint_id: int) -> Endpoint:
    """An endpoint a run may use: it exists and is not "AI assistant only"."""
    endpoint = get_or_404(db, Endpoint, endpoint_id)
    if endpoint.ai_only:
        raise HTTPException(400, f"Endpoint '{endpoint.name}' is for the AI assistant only, not for test runs")
    return endpoint


def load_entries(db: Session, body: RunCreate) -> list[dict]:
    """The endpoint list with each endpoint loaded (404 if one was deleted)."""
    return [
        {
            "endpoint": test_endpoint_or_400(db, e.endpoint_id),
            "name": e.name,
            "fields": e.fields,
            "pause_after": e.pause_after,
            "pause_minutes": e.pause_minutes,
            "pause_name": e.pause_name,
            "continue_on_failure": e.continue_on_failure,
        }
        for e in body.entries
    ]


class RunPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=NAME_MAX)
    notes: str | None = Field(None, max_length=TEXT_MAX)


def run_out(run: Run, detail: bool = False) -> dict:
    out = {
        "id": run.id,
        "name": run.name,
        "notes": run.notes,
        "status": run.status,
        "error": run.error,
        "suite_id": run.suite_id,
        "suite_name": run.suite_name,
        "load_type": (run.config or {}).get("load_type", "concurrency"),  # Runs list "Load type" column
        "load_mode": (run.config or {}).get("load_mode"),  # ... "Concurrency (Each prompt once)"
        "endpoint_id": run.endpoint_id,
        "endpoint_name": run.endpoint_name,
        "endpoint_url": run.endpoint_url,
        "model": run.model,
        "variant": run.variant or "",
        "group_id": run.group_id,
        "engine": run.config.get("engine", "builtin"),
        "engine_label": engines.ENGINE_LABELS.get(run.config.get("engine"))
        or engines.RETIRED_LABELS.get(run.config.get("engine"), "Built-in (retired)"),
        "created_by": run.created_by,
        "created_at": iso(run.created_at),
        "started_at": iso(run.started_at),
        "finished_at": iso(run.finished_at),
        "live": manager.live.get(run.id),
        "pause_after": bool(run.pause_after),
        "paused_at": iso(run.paused_at),
        "paused_until": iso(manager.paused_until(run)),
        "pause_when_over": manager.pause_when_over(run),
    }
    if detail:
        out["config"] = run.config
        # The other runs of the set, for the switcher on the run page.
        out["group"] = (
            []
            if not run.group_id
            else [
                {
                    "id": r.id,
                    "variant": r.variant,
                    "status": r.status,
                    "pause_after": bool(r.pause_after),
                    "pause_name": r.pause_name or "",
                    "paused_at": iso(r.paused_at),
                    "paused_until": iso(manager.paused_until(r)),
                    "pause_when_over": manager.pause_when_over(r),
                }
                for r in object_session(run).scalars(select(Run).where(Run.group_id == run.group_id).order_by(Run.id))
            ]
        )
        out["summary"] = {"top_errors": [], **(run.summary or {}), "by_concurrency": exports.summary_levels(run)}
        out["stages"] = [
            {
                "id": s.id,
                "repetition": s.repetition,
                "concurrency": s.concurrency,
                "started_at": iso(s.started_at),
                "metrics": s.metrics,
                "vllm": s.vllm,
                "server": vllm_metrics.flatten(s.vllm),
            }  # flat keys, as in the level summaries
            for s in run.stages
        ]
    else:
        # Headline numbers for the list: the best throughput level.
        levels = (run.summary or {}).get("by_concurrency") or []
        best = max(
            levels, key=lambda level: level["metrics"].get("output_tokens_per_s", {}).get("mean", 0), default=None
        )
        if best:
            m = best["metrics"]
            out["headline"] = {
                "concurrency": best["concurrency"],
                "output_tokens_per_s": m.get("output_tokens_per_s", {}).get("mean"),
                "ttft_ms_p50": m.get("ttft_ms_p50", {}).get("mean"),
                "latency_ms_p95": m.get("latency_ms_p95", {}).get("mean"),
            }
    return out


@router.get("/runs")
def list_runs(db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    # Every run: the list pages, sorts and filters in the browser, over all runs.
    return [run_out(r) for r in db.scalars(select(Run).order_by(Run.id.desc()))]


class RunStart(RunCreate):
    # "Save for later" in the New run window: the runs are made with status "saved" and wait,
    # out of the queue, until someone presses Run (POST /runs/{id}/start).
    save_only: bool = False


@router.post("/runs")
def create_runs(body: RunStart, db: Session = Depends(get_db), user: User = Depends(require("tester"))):
    """Start a suite on the endpoint list: one queued run per entry (or saved, see save_only)."""
    suite = get_or_404(db, Suite, body.suite_id)
    try:
        runs = make_runs(db, suite, load_entries(db, body), body.name, body.model, body.notes, user.username)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if body.save_only:
        for run in runs:
            run.status = "saved"
    db.commit()
    if not body.save_only:
        for run in runs:
            manager.enqueue(run.id)
    return [run_out(r) for r in runs]


@router.post("/runs/{run_id}/start")
def start_saved_run(run_id: int, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    """Run a run saved for later, or its whole set: its saved runs go in the queue, in order, with the
    settings they were saved with."""
    run = get_or_404(db, Run, run_id)
    runs = (
        [run]
        if not run.group_id
        else list(db.scalars(select(Run).where(Run.group_id == run.group_id).order_by(Run.id)))
    )
    saved = [r for r in runs if r.status == "saved"]
    if not saved:
        raise HTTPException(409, "This run is not saved for later")
    for r in saved:
        r.status = "queued"
    db.commit()
    for r in saved:
        manager.enqueue(r.id)
    return [run_out(r) for r in runs]


@router.get("/runs/{run_id}/clone")
def clone_run(run_id: int, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    """What the New run window needs to start a copy of this run (or of its whole set): the name with
    " - clone", the suite, the notes and every line in order (endpoint, label, kwargs, pauses).
    Nothing is started; the window opens filled in."""
    run = get_or_404(db, Run, run_id)
    runs = (
        [run]
        if not run.group_id
        else list(db.scalars(select(Run).where(Run.group_id == run.group_id).order_by(Run.id)))
    )
    suite = db.get(Suite, run.suite_id) if run.suite_id else None
    entries, missing = [], []
    for member in runs:
        # 1. The line's own kwargs: kept since this version; for older runs, what differs from the suite.
        if member.entry_fields is not None:
            fields = member.entry_fields
        else:
            suite_fields = (suite.config.get("extra_body") if suite else None) or {}
            fields = {k: v for k, v in (member.config.get("extra_body") or {}).items() if suite_fields.get(k) != v}
        # 2. A line whose endpoint was deleted cannot be cloned.
        if not member.endpoint_id or not db.get(Endpoint, member.endpoint_id):
            missing.append(member.variant or member.endpoint_name)
            continue
        # 3. The label: empty when the app made it (from the kwargs, the endpoint name, or both in a
        #    set over several endpoints), so the clone makes it the same way; a typed name is kept.
        made = fields_label(fields)
        label = (
            "" if member.variant in (made, member.endpoint_name, f"{member.endpoint_name} · {made}") else member.variant
        )
        entries.append(
            {
                "endpoint_id": member.endpoint_id,
                "name": label[:LABEL_MAX],
                "fields": fields,
                "pause_after": bool(member.pause_after),
                "pause_minutes": member.pause_minutes,
                "pause_name": member.pause_name or "",
                "continue_on_failure": bool(member.continue_on_failure),
            }
        )
    suffix = " - clone"
    return {
        "name": run.name[: NAME_MAX - len(suffix)].rstrip() + suffix,
        "suite_id": suite.id if suite else None,
        "suite_changed": bool(suite and suite.updated_at and run.created_at and suite.updated_at > run.created_at),
        "notes": run.notes or "",
        "entries": entries,
        "missing_endpoints": missing,
    }


@router.post("/runs/{run_id}/run-again")
def run_again(run_id: int, db: Session = Depends(get_db), user: User = Depends(require("tester"))):
    """Start the same test again: this run's own settings and prompts (not the suite's current
    ones), the same endpoint and model, and the same name."""
    old = get_or_404(db, Run, run_id)
    endpoint = db.get(Endpoint, old.endpoint_id) if old.endpoint_id else None
    if not endpoint:
        raise HTTPException(400, "The endpoint of this run no longer exists")
    test_endpoint_or_400(db, endpoint.id)
    # Same name as before (the Date created column tells them apart), within the name limit.
    run = Run(
        name=old.name[:NAME_MAX],
        notes=old.notes,
        suite_id=old.suite_id,
        suite_name=old.suite_name,
        endpoint_id=endpoint.id,
        endpoint_name=endpoint.name,
        endpoint_url=endpoint.base_url,
        model=old.model,
        config=old.config,
        created_by=user.username,
        variant=old.variant or "",
    )
    db.add(run)
    db.commit()
    manager.enqueue(run.id)
    return run_out(run)


# ------------------------------------------------------------------ planned tests


class RepeatIn(BaseModel):
    """When a planned test starts. Repeating ones run by a cron expression in UTC; the presets
    (hourly, daily, weekly) are made from the start time, "custom" uses the typed expression."""

    run_at: datetime  # first start; the browser sends it with its time zone
    repeat: Literal["once", "hourly", "daily", "weekly", "custom"] = "once"
    cron: str = Field("", max_length=120)  # custom only (presets are made on the server)

    @model_validator(mode="after")
    def need_cron(self):
        if self.repeat == "custom":
            self.cron = clean_cron(self.cron)
        return self


class ScheduleIn(RunCreate, RepeatIn):
    pass


def plan_times(body: RepeatIn) -> tuple[datetime, str]:
    """First start (UTC) and cron of a planned test. A one-off must lie in the future; a repeating
    test starts at the first cron time not before the chosen start (and not in the past)."""
    # Store UTC without tzinfo, like every other time in the database.
    run_at = body.run_at.astimezone(timezone.utc).replace(tzinfo=None) if body.run_at.tzinfo else body.run_at
    if body.repeat == "once":
        if run_at <= now():
            raise HTTPException(400, "The start time is in the past")
        return run_at, ""
    cron = body.cron if body.repeat == "custom" else preset_cron(body.repeat, run_at.replace(second=0, microsecond=0))
    return next_time(cron, max(run_at, now()) - timedelta(seconds=1)), cron


class CronPreview(BaseModel):
    cron: str = Field(max_length=120)
    after: datetime | None = None  # the chosen first start: the list starts there (not before now)


class SchedulePatch(BaseModel):
    enabled: bool


def schedule_out(s: Schedule, db: Session) -> dict:
    suite = db.get(Suite, s.suite_id) if s.suite_id else None
    # One name per entry of the endpoint list, with its label: "Qwen3 · Thinking off".
    by_id = {e.id: e.name for e in db.scalars(select(Endpoint).where(Endpoint.id.in_(s.endpoint_ids)))}
    entries = schedule_entries(s)
    names = [
        by_id[e["endpoint_id"]] + (f" · {e['name'] or fields_label(e['fields'])}" if e["name"] or e["fields"] else "")
        for e in entries
        if e["endpoint_id"] in by_id
    ]
    if s.enabled:
        state = "planned"
    elif s.last_error.startswith("Skipped"):
        # A skipped one-off is finished; a skipped repeating test that is off was paused by someone.
        state = "skipped" if s.repeat == "once" else "paused"
    elif s.last_error:
        state = "failed"
    elif s.repeat == "once" and s.last_run_at:
        state = "done"
    else:
        state = "paused"
    return {
        "id": s.id,
        "name": s.name,
        "suite_id": s.suite_id,
        "suite_name": suite.name if suite else "(deleted suite)",
        "endpoint_names": names,
        "missing_endpoints": len(entries) - len(names),
        "model": s.model,
        "notes": s.notes,
        "run_at": iso(s.run_at),
        "repeat": s.repeat,
        "cron": s.cron or "",
        "enabled": s.enabled,
        "state": state,
        "created_by": s.created_by,
        "last_run_at": iso(s.last_run_at),
        "last_run_ids": s.last_run_ids or [],
        "last_error": s.last_error,
    }


@router.get("/schedules")
def list_schedules(db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    """Planned tests first (soonest on top), then finished and paused ones."""
    rows = db.scalars(select(Schedule).order_by(Schedule.enabled.desc(), Schedule.run_at)).all()
    return [schedule_out(s, db) for s in rows]


@router.post("/schedules")
def create_schedule(body: ScheduleIn, db: Session = Depends(get_db), user: User = Depends(require("tester"))):
    get_or_404(db, Suite, body.suite_id)
    for entry in load_entries(db, body):
        endpoint = entry["endpoint"]
        if not (body.model or endpoint.model):
            raise HTTPException(400, f"Endpoint '{endpoint.name}' has no model set")
    run_at, cron = plan_times(body)
    schedule = Schedule(
        name=body.name,
        suite_id=body.suite_id,
        endpoint_ids=[e.endpoint_id for e in body.entries],
        model=body.model,
        notes=body.notes,
        run_at=run_at,
        repeat=body.repeat,
        cron=cron,
        created_by=user.username,
        entries=[e.model_dump() for e in body.entries],
    )
    db.add(schedule)
    db.commit()
    return schedule_out(schedule, db)


@router.patch("/schedules/{schedule_id}")
def pause_or_resume_schedule(
    schedule_id: int, body: SchedulePatch, db: Session = Depends(get_db), _: User = Depends(require("tester"))
):
    schedule = get_or_404(db, Schedule, schedule_id)
    if body.enabled and not schedule.enabled:
        # Resuming: a time that already passed moves to the next occurrence.
        if schedule.run_at <= now():
            if schedule.repeat == "once":
                raise HTTPException(400, "Its start time has passed. Plan a new test instead.")
            schedule.run_at = next_time(schedule_cron(schedule), now())
        schedule.last_error = ""
    schedule.enabled = body.enabled
    db.commit()
    return schedule_out(schedule, db)


@router.put("/schedules/{schedule_id}")
def change_schedule_times(
    schedule_id: int, body: RepeatIn, db: Session = Depends(get_db), _: User = Depends(require("tester"))
):
    """Edit window: a new start time and repeat. The test is planned again (on, last error cleared);
    the suite, endpoints and name stay."""
    schedule = get_or_404(db, Schedule, schedule_id)
    if not (schedule.suite_id and db.get(Suite, schedule.suite_id)):
        raise HTTPException(400, "Its test suite was deleted, so it cannot run again. Plan a new test instead.")
    schedule.run_at, schedule.cron = plan_times(body)
    schedule.repeat = body.repeat
    schedule.enabled, schedule.last_error = True, ""
    db.commit()
    return schedule_out(schedule, db)


@router.post("/schedules/cron-preview")
def cron_preview(body: CronPreview, _: User = Depends(require("reader"))):
    """The first 3 start times (UTC) of a cron expression from the chosen first start (or now,
    whichever is later): the same rule as plan_times. Or why it is not valid."""
    try:
        cron = clean_cron(body.cron)
    except ValueError as exc:
        return {"valid": False, "error": str(exc), "next": []}
    after = now()
    if body.after:
        chosen = body.after.astimezone(timezone.utc).replace(tzinfo=None) if body.after.tzinfo else body.after
        after = max(after, chosen)
    return {"valid": True, "cron": cron, "next": [iso(t) for t in next_times(cron, after - timedelta(seconds=1), 3)]}


@router.delete("/schedules/{schedule_id}")
def delete_schedule(schedule_id: int, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    db.delete(get_or_404(db, Schedule, schedule_id))
    db.commit()
    return {"ok": True}


@router.get("/runs/{run_id}")
def get_run(run_id: int, db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    return run_out(get_or_404(db, Run, run_id), detail=True)


@router.patch("/runs/{run_id}")
def patch_run(run_id: int, body: RunPatch, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    run = get_or_404(db, Run, run_id)
    if body.name is not None:
        # The runs of a set share one name (each keeps its own label), so rename them all.
        same_set = db.scalars(select(Run).where(Run.group_id == run.group_id)).all() if run.group_id else [run]
        for each in same_set:
            each.name = body.name
    if body.notes is not None:
        run.notes = body.notes
    db.commit()
    return run_out(run)


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: int, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    run = get_or_404(db, Run, run_id)
    if run.status in ("queued", "paused", "saved"):
        run.status = "cancelled"
        db.commit()
    elif run.status == "running":
        manager.cancel(run.id)
    return run_out(run)


@router.post("/runs/{run_id}/continue")
def continue_run(run_id: int, db: Session = Depends(get_db), _: User = Depends(require("tester"))):
    """Continue a run set that waits after a "Pause after" line: its next run goes back in line."""
    run = get_or_404(db, Run, run_id)
    if run.status != "paused":
        raise HTTPException(409, "This run is not waiting for Continue")
    run.status = "queued"
    db.commit()
    return run_out(run)


@router.delete("/runs/{run_id}")
def delete_run(run_id: int, db: Session = Depends(get_db), _: User = Depends(require("admin"))):
    run = get_or_404(db, Run, run_id)
    if run.status == "running":
        raise HTTPException(409, "Cancel the run before deleting it")
    storage.delete_runs(db, [run_id])
    return {"ok": True}


@router.get("/runs/{run_id}/samples")
def run_samples(run_id: int, db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    """Server gauges over time, for the timeline chart."""
    rows = db.scalars(select(MetricSample).where(MetricSample.run_id == run_id).order_by(MetricSample.t))
    return [{"t": round(row.t, 2), **row.data} for row in rows]


@router.get("/runs/{run_id}/prompts-file")
def run_prompts_file(
    run_id: int,
    concurrency: int | None = Query(None, ge=1, le=CACHE_COUNT_MAX),
    repetition: int = Query(1, ge=1, le=50),
    db: Session = Depends(get_db),
    _: User = Depends(require("reader")),
):
    """prompts.jsonl of one level and repetition for "Reproduce without the app" (default: the
    stage it shows). Made from the run's settings like Show command's Download; the tags and
    order the run itself used were never saved."""
    run = get_or_404(db, Run, run_id)
    reproduce = (run.summary or {}).get("reproduce") or {}
    concurrency = (
        concurrency or reproduce.get("level") or reproduce.get("concurrency") or engines.stage_levels(run.config)[0]
    )
    return prompt_file_response(run.config["engine"], run.config, concurrency, repetition)


@router.get("/runs/{run_id}/export")
def export_run(
    run_id: int,
    format: Literal["csv", "pdf"] = "csv",
    kind: Literal["summary", "stages", "requests", "server"] = "summary",
    db: Session = Depends(get_db),
    _: User = Depends(require("reader")),
):
    run = get_or_404(db, Run, run_id)
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in run.name)[:60]
    if format == "pdf":
        content, media, filename = exports.run_pdf(run), "application/pdf", f"run-{run.id}-{safe_name}.pdf"
    else:
        requests = []
        if kind == "requests":
            requests = db.scalars(
                select(RequestResult).where(RequestResult.run_id == run_id).order_by(RequestResult.id)
            ).all()
        content = exports.run_csv(run, kind, requests)
        media, filename = "text/csv", f"run-{run.id}-{safe_name}-{kind}.csv"
    return Response(content, media_type=media, headers=attachment(filename))


def compared_runs(db: Session, ids: str) -> list[Run]:
    """The runs of a comparison, in the order of ids ("3,5,8"), at most 8."""
    try:
        wanted = [int(part) for part in ids.split(",") if part][:8]
    except ValueError:
        raise HTTPException(400, "ids must be numbers separated by commas")
    by_id = {run.id: run for run in db.scalars(select(Run).where(Run.id.in_(wanted)))}
    return [by_id[i] for i in wanted if i in by_id]


@router.get("/compare/export")
def export_compare(
    ids: str, format: Literal["csv", "pdf"] = "csv", db: Session = Depends(get_db), _: User = Depends(require("reader"))
):
    """The Compare page as a CSV (every level of every run) or a PDF report."""
    runs = compared_runs(db, ids)
    if not runs:
        raise HTTPException(404, "None of these runs exist")
    name = "compare-" + "-".join(str(run.id) for run in runs)
    if format == "pdf":
        content, media, filename = exports.compare_pdf(runs), "application/pdf", f"{name}.pdf"
    else:
        content, media, filename = exports.compare_csv(runs), "text/csv", f"{name}.csv"
    return Response(content, media_type=media, headers=attachment(filename))


@router.get("/compare")
def compare_runs(ids: str, db: Session = Depends(get_db), _: User = Depends(require("reader"))):
    """Per-concurrency summaries of several runs, for the comparison page."""
    runs = compared_runs(db, ids)
    return [
        {
            "id": r.id,
            "name": r.name,
            "variant": r.variant or "",
            "model": r.model,
            "endpoint_name": r.endpoint_name,
            "engine": (r.summary or {}).get("engine_label", ""),
            "suite_name": r.suite_name,
            "status": r.status,
            "created_at": iso(r.created_at),
            "config": r.config,
            "by_concurrency": exports.summary_levels(r),
        }
        for r in runs
    ]
