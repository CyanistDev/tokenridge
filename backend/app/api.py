"""REST API. Every route says which role it needs."""

import asyncio
import contextlib
import json
import logging
import re
import shutil
import threading
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer, object_session
from starlette.background import BackgroundTask

from . import (
    agent_api,
    agents,
    audit,
    config,
    engines,
    exports,
    kubeconfigs,
    prompt_store,
    revisions,
    settings_store,
    sso,
    storage,
    tls,
    tool_access,
    tool_commands,
    vllm_metrics,
)
from . import pictures as pictures_module
from .auth import (
    AdminUser,
    CurrentUser,
    ReaderUser,
    TesterUser,
    check_basic,
    effective_role,
    hash_password,
    session_token,
    set_new_session_key,
    set_password_of,
)
from .builtin_prompts import listed_order, newest_first
from .db import (
    FINISHED,
    LABEL_MAX,
    NAME_MAX,
    Agent,
    AuditEvent,
    CaCert,
    Endpoint,
    Group,
    Kubeconfig,
    MetricSample,
    PromptImage,
    PromptSet,
    RequestResult,
    Run,
    Schedule,
    SessionDep,
    SessionLocal,
    Stage,
    Suite,
    SystemPrompt,
    User,
    as_utc,
    database_version,
    iso,
    now,
)
from .db import runs_changed as db_runs_changed
from .dispatch import dispatcher, end_pause, pause_when_over, paused_until, server_key
from .scheduling import (
    clean_cron,
    fields_label,
    make_runs,
    next_time,
    next_times,
    pictures_per_prompt,
    preset_cron,
    resolve_prompts,
    resolve_system_prompt,
    schedule_cron,
    schedule_entries,
    suite_to_save,
    suite_with_texts,
    system_prompt_source_of,
)

# Longest notes or description text, and longest URL (the usual browser limit).
TEXT_MAX = 500
URL_MAX = 2048

router = APIRouter(prefix="/api")
log = logging.getLogger("tokenridge.api")


def commit(db: Session, what: str):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        article = "An" if what[0] in "aeiou" else "A"
        raise HTTPException(409, f"{article} {what} with this name already exists") from None


def commit_revision(db: Session, kind: str, item, by: str, what: str) -> None:
    """Save a new or edited suite, prompt set or system prompt together with its revision (revisions.py)."""
    commit_flush(db, what)
    revisions.current(db, kind, item, by)
    commit(db, what)


def revision_or_404(db: Session, kind: str, item_id: int, number: int):
    revision = revisions.of_item(db, kind, item_id, number)
    if revision is None:
        raise HTTPException(404, "Not found")
    return revision


def commit_flush(db: Session, what: str):
    """Like commit, but only sends the change: the transaction stays open for a check."""
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        article = "An" if what[0] in "aeiou" else "A"
        raise HTTPException(409, f"{article} {what} with this name already exists") from None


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
def sign_in_options(db: SessionDep):
    """For the login page (no sign-in needed): is SSO offered, and with which button text."""
    settings = sso.load_settings(db)
    return {"sso": sso.is_ready(settings), "sso_label": settings["button_label"]}


@router.post("/auth/login")
def login(request: Request, db: SessionDep):
    """Local account: send credentials as a Basic auth header; get a session cookie back."""
    user = check_basic(request, db)
    if not user:
        raise HTTPException(401, "Wrong username or password")
    request.session.update(uid=user.id, pw=session_token(user))
    user.last_login_at = now()
    db.commit()
    audit.record(user.username, "Signed in", address=client_address(request), category="sign_ins")
    return me_out(user)


def client_address(request: Request) -> str:
    return request.client.host if request.client else ""


def sso_error(code: str, detail, request: Request | None = None) -> RedirectResponse:
    """Back to the sign-in page with a code only; the page shows a fixed text for it (never text from
    the address). The details go to the app log."""
    log.warning("SSO sign-in error (%s): %s", code, detail)
    address = client_address(request) if request else ""
    audit.record("", f"SSO sign-in failed: {code}", address=address, category="failed_sign_ins")
    return RedirectResponse(f"/?sso_error={code}")


@router.get("/auth/sso/login")
async def sso_login(request: Request):
    """Start SSO sign-in: send the browser to the provider's sign-in page."""
    settings, client = await sso_ready_or_404()
    try:
        return await client.authorize_redirect(request, sso.redirect_uri(settings, request))
    except Exception as exc:
        return await asyncio.to_thread(sso_error, "unreachable", exc, request)


@router.get("/auth/sso/callback", name="sso_callback")
async def sso_callback(request: Request):
    """The provider sends the browser back here after sign-in."""
    settings, client = await sso_ready_or_404()
    try:
        if request.query_params.get("error"):
            reason = request.query_params.get("error_description") or request.query_params["error"]
            return await asyncio.to_thread(sso_error, "denied", reason[:300], request)
        token = await client.authorize_access_token(request)
        claims = dict(token.get("userinfo") or {})
        # Some providers only put groups in the userinfo answer, not in the ID token.
        if not sso.groups_from_claims(claims, settings["groups_claim"]):
            with contextlib.suppress(Exception):
                claims.update({k: v for k, v in (await client.userinfo(token=token)).items() if k not in claims})
        user = await asyncio.to_thread(sso.sign_in_new_session, settings, claims)
    except sso.UsernameTaken as exc:
        return await asyncio.to_thread(sso_error, "name_taken", exc, request)
    except Exception as exc:
        return await asyncio.to_thread(sso_error, "failed", exc, request)
    # "via" and "sso_sid" let Sign out also end the session at the provider.
    request.session.update(
        uid=user.id, pw=session_token(user), via="sso", sso_sid=sso.remember_id_token(token.get("id_token"))
    )
    await asyncio.to_thread(
        audit.record, user.username, "Signed in with SSO", address=client_address(request), category="sign_ins"
    )
    return RedirectResponse("/")


async def sso_ready_or_404() -> tuple[dict, object]:
    ready = await asyncio.to_thread(sso.ready_client)
    if not ready:
        raise HTTPException(404, "SSO sign-in is not set up")
    return ready


@router.post("/auth/logout")
async def logout(request: Request):
    """End the TokenRidge session. For someone who signed in with SSO, also return the provider's
    sign-out address; the browser goes there, so the SSO button does not sign straight back in."""
    via_sso, sid = request.session.get("via") == "sso", request.session.get("sso_sid")
    await asyncio.to_thread(record_sign_out, request.session.get("uid"), client_address(request))
    request.session.clear()
    ready = await asyncio.to_thread(sso.ready_client) if via_sso else None
    redirect = await sso.provider_logout_url(*ready, request, sid) if ready else None
    return {"ok": True, "redirect": redirect}


def record_sign_out(user_id: int | None, address: str) -> None:
    with SessionLocal() as db:
        user = db.get(User, user_id) if user_id else None
    if user:
        audit.record(user.username, "Signed out", address=address, category="sign_ins")


@router.get("/auth/me")
def me(user: CurrentUser):
    return me_out(user)


@router.post("/auth/sign-out-everywhere")
def sign_out_everywhere(request: Request, user: CurrentUser, db: SessionDep):
    """A new session key: every other browser and device is signed out; this one stays signed in."""
    set_new_session_key(user)
    db.commit()
    if request.session.get("uid") == user.id:
        request.session["pw"] = session_token(user)
    return {"ok": True}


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


NO_ADMIN_LEFT = "This would leave no admin: make someone else an admin first"


def commit_keeping_an_admin(db: Session, what: str = "group") -> None:
    """Commit, unless the change leaves nobody with the admin role (directly or through a group)."""
    commit_flush(db, what)
    db.expire_all()  # read users and groups as they are now, with the change
    if not any(effective_role(user) == "admin" for user in db.scalars(select(User))):
        db.rollback()
        raise HTTPException(400, NO_ADMIN_LEFT)
    db.commit()


@router.get("/users")
def list_users(db: SessionDep, _: AdminUser):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.username))]


@router.post("/users")
def create_user(body: UserCreate, db: SessionDep, _: AdminUser):
    """Create a local account (SSO users are created by their first sign-in)."""
    user = User(username=body.username, role=body.role, source="local", password_hash=hash_password(body.password))
    db.add(user)
    commit(db, "user")
    return user_out(user)


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserPatch, db: SessionDep, admin: AdminUser):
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
    commit_keeping_an_admin(db)
    return user_out(user)


@router.delete("/users/{user_id}")
def delete_user(user_id: int, db: SessionDep, admin: AdminUser):
    user = get_or_404(db, User, user_id)
    if user.id == admin.id:
        raise HTTPException(400, "You cannot delete your own account")
    db.delete(user)
    commit_keeping_an_admin(db)
    return {"ok": True}


@router.put("/users/{user_id}/password")
def set_password(
    user_id: int,
    body: PasswordIn,
    request: Request,
    db: SessionDep,
    admin: AdminUser,
):
    user = get_or_404(db, User, user_id)
    if user.source != "local":
        raise HTTPException(400, "SSO users sign in with their provider and have no password here")
    set_password_of(user, body.password)  # also signs that user's sessions out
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
def list_groups(db: SessionDep, _: AdminUser):
    return [group_out(g) for g in db.scalars(select(Group).order_by(Group.name))]


def _set_members(db: Session, group: Group, member_ids: list[int]):
    """Set members by hand. SSO users whose groups are synced keep their current state."""
    synced = sso.load_settings(db)["sync_groups"]
    wanted = {get_or_404(db, User, user_id) for user_id in member_ids}
    kept = [u for u in group.members if u.source == "sso" and synced]
    group.members = kept + [u for u in wanted if not (u.source == "sso" and synced)]


@router.post("/groups")
def create_group(body: GroupIn, db: SessionDep, _: AdminUser):
    group = Group(name=body.name, role=body.role, sso_group=body.sso_group.strip(), description=body.description)
    db.add(group)
    if body.member_ids:
        _set_members(db, group, body.member_ids)
    commit(db, "group")
    return group_out(group)


@router.put("/groups/{group_id}")
def update_group(group_id: int, body: GroupIn, db: SessionDep, _: AdminUser):
    group = get_or_404(db, Group, group_id)
    group.name, group.role, group.description = body.name, body.role, body.description
    group.sso_group = body.sso_group.strip()
    if body.member_ids is not None:
        _set_members(db, group, body.member_ids)
    commit_keeping_an_admin(db)
    return group_out(group)


@router.delete("/groups/{group_id}")
def delete_group(group_id: int, db: SessionDep, _: AdminUser):
    db.delete(get_or_404(db, Group, group_id))
    commit_keeping_an_admin(db)
    return {"ok": True}


# ------------------------------------------------------------------ audit log (admin)

AUDIT_SHOWN = 5000  # the newest lines on the Audit log page


def audit_out(event: AuditEvent) -> dict:
    """One line for the list: what its window shows, not the details themselves (an item before and after
    can be large; GET /audit/{id} gives them)."""
    details = event.details or {}
    shows = "changes" if "before" in details and "after" in details else ""
    shows = shows or ("item" if "after" in details else "deleted" if "before" in details else "")
    return {
        "id": event.id,
        "at": iso(event.at),
        "username": event.username,
        "action": event.action,
        "target_kind": event.target_kind,
        "target_id": event.target_id,
        "target_name": event.target_name,
        "shows": shows or ("details" if details else ""),
        "address": event.address,
    }


class AuditSettingsIn(BaseModel):
    """Settings -> Audit log: on or off (off by default), the event types recorded and how long lines are kept."""

    enabled: bool
    changes: bool
    sign_ins: bool
    failed_sign_ins: bool
    agent_sign_ups: bool
    keep_days: int = Field(ge=0, le=3650)  # 0 = keep forever


@router.get("/settings/audit")
def get_audit_settings(db: SessionDep, _: AdminUser):
    return settings_store.get_setting(db, "audit")


@router.put("/settings/audit")
def put_audit_settings(body: AuditSettingsIn, db: SessionDep, _: AdminUser):
    return settings_store.save_setting(db, "audit", body.model_dump())


@router.get("/audit")
def list_audit(db: SessionDep, _: AdminUser, limit: Annotated[int, Query(ge=1, le=50_000)] = AUDIT_SHOWN):
    """The newest audit lines first, how many there are in all, and whether the log is on."""
    events = db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit))
    return {
        "events": [audit_out(e) for e in events],
        "total": db.scalar(select(func.count(AuditEvent.id))),
        "enabled": settings_store.get_setting(db, "audit")["enabled"],
    }


@router.get("/audit/{event_id}")
def get_audit_line(event_id: int, db: SessionDep, _: AdminUser):
    """One line with its details: the item before and after, the fields that changed."""
    event = get_or_404(db, AuditEvent, event_id)
    return {**audit_out(event), "details": event.details or {}}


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
def get_sso_settings(request: Request, db: SessionDep, _: AdminUser):
    settings = sso.load_settings(db)
    return {
        **sso.public_settings(settings),
        "redirect_uri": sso.redirect_uri(settings, request),
        "post_logout_uri": sso.post_logout_uri(settings, request),
    }


@router.put("/settings/sso")
def put_sso_settings(body: SsoSettingsIn, request: Request, db: SessionDep, _: AdminUser):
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


def sso_discovery() -> tuple[str, object]:
    """The address of the provider's discovery document, and how to check its certificate."""
    with SessionLocal() as db:
        settings = sso.load_settings(db)
        if not settings["issuer"]:
            raise HTTPException(400, "Fill in the issuer URL first")
        url = settings["issuer"].rstrip("/") + "/.well-known/openid-configuration"
        return url, tls.verify_setting(True, list(db.scalars(select(CaCert.pem))))


@router.post("/settings/sso/test")
async def test_sso_settings(_: AdminUser):
    """Check that the provider's discovery document can be read with the current settings."""
    url, verify = await asyncio.to_thread(sso_discovery)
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
def list_ca_certs(db: SessionDep, _: AdminUser):
    return [ca_out(c) for c in db.scalars(select(CaCert).order_by(CaCert.name))]


@router.post("/settings/ca-certs")
def add_ca_cert(body: CaCertIn, db: SessionDep, _: AdminUser):
    pem = body.pem.strip()
    try:
        tls.describe_pem(pem)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    cert = CaCert(name=body.name, pem=pem)
    db.add(cert)
    commit(db, "certificate")
    return ca_out(cert)


# ------------------------------------------------------------------ kubeconfigs


class KubeconfigIn(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    content: str = Field(min_length=1, max_length=kubeconfigs.CONTENT_MAX + 100_000)


class KubeconfigPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=50)
    content: str | None = Field(None, min_length=1, max_length=kubeconfigs.CONTENT_MAX + 100_000)


def kubeconfig_out(item: Kubeconfig) -> dict:
    """Never the content: its contexts and cluster addresses only."""
    summary = item.summary or {}
    return {
        "id": item.id,
        "name": item.name,
        "contexts": summary.get("contexts", []),
        "clusters": summary.get("clusters", []),
        "created_by": item.created_by,
        "created_at": iso(item.created_at),
    }


def checked_kubeconfig(content: str) -> dict:
    try:
        return kubeconfigs.check(content)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/kubeconfigs")
def list_kubeconfigs(db: SessionDep, _: AdminUser):
    return [kubeconfig_out(k) for k in db.scalars(select(Kubeconfig).order_by(Kubeconfig.name))]


@router.get("/kubeconfigs/names")
def kubeconfig_names(db: SessionDep, _: TesterUser):
    """For the kubectl and helm tasks of New run."""
    return [{"id": k.id, "name": k.name} for k in db.scalars(select(Kubeconfig).order_by(Kubeconfig.name))]


@router.post("/kubeconfigs")
def add_kubeconfig(body: KubeconfigIn, db: SessionDep, user: AdminUser):
    summary = checked_kubeconfig(body.content)
    item = Kubeconfig(name=body.name.strip(), content=body.content, summary=summary, created_by=user.username)
    db.add(item)
    commit(db, "kubeconfig")
    return kubeconfig_out(item)


@router.put("/kubeconfigs/{kubeconfig_id}")
def update_kubeconfig(kubeconfig_id: int, body: KubeconfigPatch, db: SessionDep, _: AdminUser):
    item = get_or_404(db, Kubeconfig, kubeconfig_id)
    if body.content is not None:
        item.summary, item.content = checked_kubeconfig(body.content), body.content
    if body.name is not None:
        item.name = body.name.strip()
    commit(db, "kubeconfig")
    return kubeconfig_out(item)


@router.post("/kubeconfigs/{kubeconfig_id}/test")
async def test_kubeconfig(kubeconfig_id: int, _: AdminUser, agent_id: int | None = None):
    """On the chosen agent: the cluster's version and what this kubeconfig may do (kubectl auth can-i --list)."""

    def prepare(db: Session) -> tuple[Agent, dict]:
        item = get_or_404(db, Kubeconfig, kubeconfig_id)
        job = {"what": "kubeconfig", "kubeconfig": item.content, "ca_pems": agent_api.trusted_pems(db)}
        return checking_agent(db, agent_id), job

    return await check_on_agent(prepare, seconds=45)


@router.delete("/kubeconfigs/{kubeconfig_id}")
def delete_kubeconfig(kubeconfig_id: int, db: SessionDep, _: AdminUser):
    """Tasks that use it fail with a clear reason when they run."""
    db.delete(get_or_404(db, Kubeconfig, kubeconfig_id))
    db.commit()
    return {"ok": True}


@router.delete("/settings/ca-certs/{cert_id}")
def delete_ca_cert(cert_id: int, db: SessionDep, _: AdminUser):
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


class EndpointTestIn(EndpointIn):
    """The values of the endpoint window, not saved. endpoint_id: the endpoint being edited; its stored key
    is used while the key field is empty, as Save does."""

    name: str = "not saved"
    endpoint_id: int | None = None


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
        # No autoflush: a duplicate name must reach commit(), which turns it into a clear 409.
        with db.no_autoflush:
            others = list(db.scalars(select(Endpoint).where(Endpoint.ai_default, Endpoint.id != endpoint.id)))
        for other in others:
            other.ai_default = False


def get_or_404(db: Session, model, item_id: int):
    item = db.get(model, item_id)
    if not item:
        raise HTTPException(404, f"{model.__name__} not found")
    return item


KEY_FOR_NEW_SERVER = "Type the API key again: the new address points to another server than the saved one"


def server_of(url: str) -> tuple[str, str, int | None]:
    """Scheme, host and port of an address (the port filled in for http and https)."""
    parts = urlsplit(url.strip())
    try:
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme.lower())
    except ValueError:  # not a number: never the same server as a valid address
        port = -1
    return parts.scheme.lower(), (parts.hostname or "").lower(), port


def key_stays_with_its_server(saved: Endpoint, body: EndpointIn) -> None:
    """A kept (not typed) API key may only go to the server it was saved for: another scheme, host or
    port needs the key typed again, so a saved key can never be sent somewhere new."""
    if body.api_key is None and saved.api_key and server_of(body.base_url) != server_of(saved.base_url):
        raise HTTPException(400, KEY_FOR_NEW_SERVER)


def refuse_same_model(db: Session, body: EndpointIn, endpoint: Endpoint | None = None) -> None:
    """One endpoint per model (owner, 2026-12-05): runs wait per endpoint, so a second endpoint with the same
    address and model name could test that model at the same time. Editing an endpoint without changing its
    address or model is always allowed (older copies stay editable)."""

    def model_at(item) -> tuple[str, str]:
        return server_key(item.base_url), (item.model or "").strip()

    if endpoint is not None and model_at(endpoint) == model_at(body):
        return
    others = list(db.scalars(select(Endpoint)))
    if any(other is not endpoint and other.name == body.name.strip() for other in others):
        return  # a taken name is refused with its own clearer message when saving
    for other in others:
        if other is not endpoint and model_at(other) == model_at(body):
            raise HTTPException(
                409,
                f'"{other.name}" already has this address and model name. Use it, or change the address or model name.',
            )


@router.get("/endpoints")
def list_endpoints(db: SessionDep, _: ReaderUser):
    return [endpoint_out(e) for e in db.scalars(select(Endpoint).order_by(Endpoint.name))]


@router.post("/endpoints")
def create_endpoint(body: EndpointIn, db: SessionDep, _: TesterUser):
    refuse_same_model(db, body)
    endpoint = Endpoint(**body.model_dump(exclude={"api_key"}), api_key=body.api_key or "")
    db.add(endpoint)
    keep_one_ai_default(db, endpoint)
    commit(db, "endpoint")
    return endpoint_out(endpoint)


@router.put("/endpoints/{endpoint_id}")
def update_endpoint(endpoint_id: int, body: EndpointIn, db: SessionDep, _: TesterUser):
    endpoint = get_or_404(db, Endpoint, endpoint_id)
    key_stays_with_its_server(endpoint, body)
    refuse_same_model(db, body, endpoint)
    for key, value in body.model_dump(exclude={"api_key"}).items():
        setattr(endpoint, key, value)
    if body.api_key is not None:
        endpoint.api_key = body.api_key
    keep_one_ai_default(db, endpoint)
    commit(db, "endpoint")
    return endpoint_out(endpoint)


@router.delete("/endpoints/{endpoint_id}")
def delete_endpoint(endpoint_id: int, db: SessionDep, _: AdminUser):
    db.delete(get_or_404(db, Endpoint, endpoint_id))
    db.commit()
    return {"ok": True}


def endpoint_check(endpoint_of: Callable[[Session], Endpoint], agent_id: int | None, what: str):
    """The prepare step of check_on_agent for an endpoint check, done by an agent (the same network path a
    benchmark uses). endpoint_of(db) gives the endpoint."""

    def prepare(db: Session) -> tuple[Agent, dict]:
        endpoint = endpoint_of(db)
        return checking_agent(db, agent_id), {**agent_api.endpoint_job(db, endpoint), "what": what}

    return prepare


def saved_endpoint(endpoint_id: int) -> Callable[[Session], Endpoint]:
    return lambda db: get_or_404(db, Endpoint, endpoint_id)


def checking_agent(db: Session, agent_id: int | None) -> Agent:
    if agent_id is None:
        raise HTTPException(409, "Pick an agent to check from: checks run on an agent (Settings -> Agents)")
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(404, "That agent no longer exists")
    if agents.agent_status(db, agent) in ("offline", "off", "needs_token"):
        raise HTTPException(503, f"The agent '{agent.name}' is offline, turned off or needs a sign-up token")
    return agent


async def check_on_agent(prepare: Callable[[Session], tuple[Agent, dict]], seconds: int = 30) -> dict:
    """Ask an agent for a check and wait for its answer. prepare(db) picks the agent and makes the job, in a
    worker thread with its own database session: the wait holds no connection."""
    agent_id, agent_name, job = await asyncio.to_thread(prepared_check, prepare)
    try:
        return await dispatcher.ask_check(agent_id, job, timeout=seconds)
    except TimeoutError:
        raise HTTPException(504, f"The agent '{agent_name}' did not answer within {seconds} seconds") from None


def prepared_check(prepare: Callable[[Session], tuple[Agent, dict]]) -> tuple[int, str, dict]:
    with SessionLocal() as db:
        agent, job = prepare(db)
        return agent.id, agent.name, job


@router.post("/endpoints/test")
async def test_unsaved_endpoint(body: EndpointTestIn, _: TesterUser, agent_id: int | None = None):
    """The same three checks for values that are not saved (Add or Edit endpoint). Nothing is stored."""

    def draft(db: Session) -> Endpoint:
        key = body.api_key
        if key is None and body.endpoint_id is not None:
            saved = get_or_404(db, Endpoint, body.endpoint_id)
            key_stays_with_its_server(saved, body)
            key = saved.api_key
        return Endpoint(**body.model_dump(exclude={"api_key", "endpoint_id"}), api_key=key or "")  # never added

    return await check_on_agent(endpoint_check(draft, agent_id, "test"))


@router.post("/endpoints/{endpoint_id}/test")
async def test_endpoint(endpoint_id: int, _: TesterUser, agent_id: int | None = None):
    """Three checks, on the chosen agent: 1. the API lists its models, 2. a tiny chat completion
    answers, 3. the metrics page can be read."""
    return await check_on_agent(endpoint_check(saved_endpoint(endpoint_id), agent_id, "test"))


@router.get("/endpoints/{endpoint_id}/server-metrics")
async def endpoint_server_metrics(endpoint_id: int, _: TesterUser, agent_id: int | None = None):
    """Every metric the endpoint's /metrics page offers (read by the chosen agent), so a suite can record it."""
    answer = await check_on_agent(endpoint_check(saved_endpoint(endpoint_id), agent_id, "server_metrics"))
    if answer.get("error"):
        raise HTTPException(502, str(answer["error"])[:300])
    return answer.get("metrics") or []


@router.get("/server-metrics")
def server_metric_catalog(_: ReaderUser):
    """vLLM metrics the app knows, with explanations and which are on by default."""
    return vllm_metrics.catalog()


# ------------------------------------------------------------------ agents


class AgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=50)


class AgentPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=50)
    enabled: bool | None = None


def agent_version_differs(agent: Agent) -> bool:
    """The agent reports another TokenRidge version than this app's. "dev" (an agent built without a version)
    and a missing value are unknown, not a mismatch."""
    version = (agent.versions or {}).get("agent")
    return bool(version) and version != "dev" and version != config.APP_VERSION


def agent_out(db: Session, agent: Agent) -> dict:
    """An agent for the Agents section; never its key or sign-up token."""
    built_for = {engine: engines.engine_version(engine) for engine in engines.ADAPTERS}
    reported = agent.versions or {}
    return {
        "id": agent.id,
        "name": agent.name,
        "shared_key": agent.shared_key,
        "enabled": agent.enabled,
        "status": agents.agent_status(db, agent),
        "current_run_id": agents.running_run_id(db, agent),
        "last_contact_at": iso(agent.last_contact_at),
        "last_address": agent.last_address,
        "versions": reported,
        "app_version": config.APP_VERSION,
        "agent_version_differs": agent_version_differs(agent),
        "versions_differ": any(reported.get(k) and reported[k] != v for k, v in built_for.items()),
        "created_by": agent.created_by,
        "created_at": iso(agent.created_at),
    }


@router.get("/agents/sign-up")
def agent_sign_up(_: AdminUser):
    """True: agents join only with tokens made on the Agents page; false: with AGENT_SIGNUP_TOKEN from .env."""
    return {"secure_agents": config.SECURE_AGENTS}


@router.get("/agents")
def list_agents(db: SessionDep, _: AdminUser):
    return [agent_out(db, a) for a in db.scalars(select(Agent).order_by(Agent.name))]


@router.get("/agents/names")
def list_agent_names(db: SessionDep, _: ReaderUser):
    """Names, status and the version check, for the agent pickers (New run, Check from)."""
    return [
        {
            "id": a.id,
            "name": a.name,
            "status": agents.agent_status(db, a),
            "agent_version": (a.versions or {}).get("agent"),
            "app_version": config.APP_VERSION,
            "agent_version_differs": agent_version_differs(a),
        }
        for a in db.scalars(select(Agent).order_by(Agent.name))
    ]


def unique_agent_name_or_409(db: Session, name: str, agent_id: int | None = None) -> str:
    name = name.strip()
    other = db.scalar(select(Agent).where(Agent.name == name))
    if other is not None and other.id != agent_id:
        raise HTTPException(409, "An agent with this name already exists")
    return name


@router.post("/agents")
def create_agent(body: AgentIn, db: SessionDep, user: AdminUser):
    """A new agent and its sign-up token, shown only now."""
    agent, token = agents.create_agent(db, unique_agent_name_or_409(db, body.name), user.username)
    db.commit()
    return {"agent": agent_out(db, agent), "signup_token": token}


@router.put("/agents/{agent_id}")
def update_agent(agent_id: int, body: AgentPatch, db: SessionDep, _: AdminUser):
    agent = get_or_404(db, Agent, agent_id)
    if body.name is not None:
        agent.name = unique_agent_name_or_409(db, body.name, agent.id)
    if body.enabled is not None:
        agent.enabled = body.enabled
    db.commit()
    return agent_out(db, agent)


@router.post("/agents/{agent_id}/signup-token")
def new_agent_signup_token(agent_id: int, db: SessionDep, _: AdminUser):
    """A fresh sign-up token; the old one and the agent's current key stop working."""
    agent = get_or_404(db, Agent, agent_id)
    token = agents.new_signup_token(db, agent)
    db.commit()
    return {"signup_token": token}


@router.delete("/agents/{agent_id}")
def delete_agent(agent_id: int, db: SessionDep, _: AdminUser):
    """Remove an agent: its key stops working, its running run is cancelled and its waiting runs fail."""
    agent = get_or_404(db, Agent, agent_id)
    for schedule in db.scalars(select(Schedule).where(Schedule.agent_id == agent.id)):
        # Its planned tests stop: they would otherwise run on another agent (another network path).
        schedule.enabled, schedule.last_error = False, AGENT_REMOVED
    for run in db.scalars(select(Run).where(Run.agent_id == agent.id, Run.status.in_(["running", "queued", "paused"]))):
        end_pause(run, "stopped")
        run.status = "cancelled" if run.status == "running" else "failed"
        run.error, run.finished_at = "The agent was removed", now()
        dispatcher.forget(run.id)
    db.delete(agent)
    db.commit()
    return {"ok": True}


AGENT_REMOVED = "Its agent was removed: plan the test again with another agent."


def run_agent_or_400(db: Session, agent_id: int | None) -> Agent:
    """The agent a run goes to: the chosen one."""
    if agent_id is None:
        raise HTTPException(400, "Pick an agent to run the test")
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(400, "That agent no longer exists: pick another one")
    if not agent.enabled:
        raise HTTPException(400, f"The agent '{agent.name}' is turned off")
    return agent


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
    # Picture ids per prompt, in the order of `prompts` (shorter or empty = no pictures).
    prompt_images: list[list[int]] = Field(default_factory=list, max_length=SET_PROMPTS_MAX)

    @model_validator(mode="after")
    def drop_empty(self) -> "PromptSetIn":
        """Empty boxes are dropped; a prompt with pictures needs a text too."""
        if len(self.prompt_images) > len(self.prompts):
            raise ValueError("there are more picture lists than prompts")
        pictures = [
            list(self.prompt_images[i]) if i < len(self.prompt_images) else [] for i in range(len(self.prompts))
        ]
        kept = []
        for number, (text, ids) in enumerate(zip(self.prompts, pictures, strict=True), 1):
            if len(ids) > pictures_module.MAX_PER_PROMPT:
                raise ValueError(f"prompt {number} has more than {pictures_module.MAX_PER_PROMPT} pictures")
            if text.strip():
                kept.append((text.strip(), ids))
            elif ids:
                raise ValueError(f"prompt {number} has pictures but no text: add a question about them")
        if not kept:
            raise ValueError("a prompt set needs at least one prompt")
        self.prompts = [text for text, _ in kept]
        self.prompt_images = [ids for _, ids in kept] if any(ids for _, ids in kept) else []
        return self

    @field_validator("prompts")
    @classmethod
    def valid_prompts(cls, value: list[str]) -> list[str]:
        # 1. At least one box must have text (empty ones are dropped after this check).
        if not any(p.strip() for p in value):
            raise ValueError("a prompt set needs at least one prompt")
        # 2. Size limits, per prompt and for the whole set.
        for number, prompt in enumerate(value, 1):
            if len(prompt.strip()) > PROMPT_MAX:
                raise ValueError(f"prompt {number} is longer than {PROMPT_MAX:,} characters")
        if sum(len(p.strip()) for p in value) > SET_CHARS_MAX:
            raise ValueError(f"all prompts together are longer than {SET_CHARS_MAX:,} characters")
        return value


def library_item_out(s: PromptSet | SystemPrompt, used_by: list[dict], characters: int, preview: str) -> dict:
    """What prompt sets and system prompts show alike in their lists."""
    return {
        "id": s.id,
        "name": s.name,
        "description": s.description,
        "source": s.source or "",
        "locked": bool(s.locked),
        "characters": characters,
        "preview": preview[:300],
        "created_by": s.created_by,
        "created_at": iso(s.created_at),
        "updated_at": iso(s.updated_at),
        "used_by": used_by,
    }


def set_out(s: PromptSet, used_by: list[dict], full: bool = False, sizes: dict[int, int] | None = None) -> dict:
    """A prompt set. Lists get the count, total size and a preview of the first prompt; the
    prompts themselves (each up to a million characters) only come with full=True.
    sizes: text id -> characters (prompt_store.sizes), read once for a whole list."""
    ids = s.prompt_ids or []
    sizes = sizes if sizes is not None else prompt_store.sizes(db_of(s), ids)
    preview = prompt_store.text_of(db_of(s), ids[0]) if ids else ""
    out = library_item_out(s, used_by, characters=sum(sizes.get(i, 0) for i in ids), preview=preview)
    out["count"] = len(ids)
    out["pictures"] = sum(len(pictures or []) for pictures in s.prompt_images or [])
    if full:
        out["prompts"] = prompt_store.texts(db_of(s), ids)
        out["prompt_images"] = pictures_per_prompt(s)
    return out


def db_of(item) -> Session:
    return object_session(item)


def copy_name(name: str, taken: set[str]) -> str:
    """ "<name> (copy)", or "(copy 2)", "(copy 3)"... when taken; always within the name limit."""
    number, copy = 1, f"{name[: NAME_MAX - 7].rstrip()} (copy)"
    while copy in taken:
        number += 1
        suffix = f" (copy {number})"
        copy = name[: NAME_MAX - len(suffix)].rstrip() + suffix
    return copy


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
def list_prompt_sets(db: SessionDep, _: ReaderUser):
    usage = suites_using(db)
    rows = listed_order(db.scalars(select(PromptSet)).all(), newest_first)
    sizes = prompt_store.sizes(db, [text_id for s in rows for text_id in s.prompt_ids or []])
    return [set_out(s, usage.get(s.id, []), sizes=sizes) for s in rows]


@router.get("/prompt-sets/{set_id}")
def get_prompt_set(set_id: int, db: SessionDep, _: ReaderUser):
    """One set with all its prompts."""
    return set_out(get_or_404(db, PromptSet, set_id), suites_using(db).get(set_id, []), full=True)


@router.post("/prompt-sets")
def create_prompt_set(body: PromptSetIn, db: SessionDep, user: TesterUser):
    checked_pictures(db, body.prompt_images)
    prompt_set = PromptSet(
        name=body.name,
        description=body.description,
        prompt_ids=prompt_store.store(db, body.prompts),
        prompt_images=body.prompt_images,
        created_by=user.username,
    )
    db.add(prompt_set)
    commit_revision(db, "prompt_set", prompt_set, user.username, "prompt set")
    return set_out(prompt_set, [], full=True)


@router.put("/prompt-sets/{set_id}")
def update_prompt_set(set_id: int, body: PromptSetIn, db: SessionDep, user: TesterUser):
    """Suites that use this set get the new prompts for their next runs; past runs keep theirs."""
    prompt_set = editable_set(db, set_id)
    checked_pictures(db, body.prompt_images)
    prompt_set.name, prompt_set.description = body.name, body.description
    prompt_set.prompt_ids = prompt_store.store(db, body.prompts)  # only changed prompts are new texts
    prompt_set.prompt_images = body.prompt_images
    commit_revision(db, "prompt_set", prompt_set, user.username, "prompt set")
    return set_out(prompt_set, suites_using(db).get(prompt_set.id, []), full=True)


def prompt_set_draft(db: Session, name: str, description: str, prompt_ids: list, prompt_images: list) -> dict:
    """Clone: a new set for the New prompt set window, saved only by its Save (POST /prompt-sets)."""
    images = [
        list(prompt_images[i]) if i < len(prompt_images) and prompt_images[i] else [] for i in range(len(prompt_ids))
    ]
    return {
        "name": copy_name(name, set(db.scalars(select(PromptSet.name)))),
        "description": description or "",
        "prompts": prompt_store.texts(db, prompt_ids),
        "prompt_images": images,
    }


@router.get("/prompt-sets/{set_id}/clone")
def clone_prompt_set(set_id: int, db: SessionDep, _: TesterUser):
    """Any set (built-in or not) as a draft named "<name> (copy)", "(copy 2)"...; nothing is saved."""
    source = get_or_404(db, PromptSet, set_id)
    return prompt_set_draft(db, source.name, source.description, source.prompt_ids or [], source.prompt_images or [])


@router.get("/prompt-sets/{set_id}/revisions")
def prompt_set_revisions(set_id: int, db: SessionDep, _: ReaderUser):
    """Every saved state of the set, newest first: what changed, who, when, the runs that used it."""
    get_or_404(db, PromptSet, set_id)
    return revisions.listing(db, "prompt_set", set_id)


@router.get("/prompt-sets/{set_id}/revisions/{number}")
def prompt_set_revision(set_id: int, number: int, db: SessionDep, _: ReaderUser):
    return revisions.details(db, revision_or_404(db, "prompt_set", set_id, number))


@router.get("/prompt-sets/{set_id}/revisions/{number}/clone")
def clone_prompt_set_revision(set_id: int, number: int, db: SessionDep, _: TesterUser):
    """The set as it was in this revision, as a draft; nothing is saved."""
    revision = revision_or_404(db, "prompt_set", set_id, number)
    data = revision.data or {}
    return prompt_set_draft(
        db, revision.name, data.get("description") or "", revision.prompt_ids or [], data.get("prompt_images") or []
    )


@router.delete("/prompt-sets/{set_id}")
def delete_prompt_set(set_id: int, db: SessionDep, _: AdminUser):
    prompt_set = editable_set(db, set_id)
    used_by = suites_using(db).get(set_id, [])
    if used_by:
        raise HTTPException(
            409, f"Used by suite(s): {', '.join(u['name'] for u in used_by)}. Remove it from them first."
        )
    db.delete(prompt_set)
    revisions.forget_item(db, "prompt_set", set_id)
    db.commit()
    return {"ok": True}


def checked_pictures(db: Session, prompt_images: list[list[int]]) -> None:
    try:
        pictures_module.check_set_pictures(db, prompt_images)
    except pictures_module.PictureError as exc:
        raise HTTPException(400, str(exc)) from exc


# ------------------------------------------------------------------ pictures on prompts


@router.post("/pictures")
async def upload_picture(request: Request, _: TesterUser):
    """One picture for a prompt (the body is the file itself, JPEG, PNG or WebP). The same picture
    uploaded twice is stored once. It is kept once a prompt set uses it; an unused one is removed by
    the hourly clean-up after a day."""
    data = await limited_body(request, pictures_module.MAX_BYTES)
    return await asyncio.to_thread(store_picture, data)


def store_picture(data: bytes) -> dict:
    with SessionLocal() as db:
        try:
            picture = pictures_module.store(db, data, pictures_module.checked(data))
        except pictures_module.PictureError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.commit()
        return pictures_module.picture_out(picture)


async def limited_body(request: Request, max_bytes: int) -> bytes:
    """The request body, refused with 413 as soon as it is bigger than max_bytes (also when the
    sender gives no length)."""
    too_big = HTTPException(413, f"A picture can be at most {max_bytes // (1024 * 1024)} MB")
    if int(request.headers.get("content-length") or 0) > max_bytes:
        raise too_big
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > max_bytes:
            raise too_big
    return bytes(data)


@router.get("/pictures/{picture_id}")
def get_picture(picture_id: int, db: SessionDep, _: ReaderUser):
    picture = get_or_404(db, PromptImage, picture_id)
    return Response(
        picture.data,
        media_type=picture.media_type,
        headers={"Cache-Control": "private, max-age=86400"},  # nosniff: added to every answer (main.py)
    )


class PictureIds(BaseModel):
    ids: list[int] = Field(max_length=20_000)


@router.post("/pictures/info")
def pictures_info(body: PictureIds, db: SessionDep, _: ReaderUser):
    """Size and format of pictures by id (for the thumbnails' labels), without the pictures."""
    return list(pictures_module.info(db, [body.ids]).values())


# ------------------------------------------------------------------ system prompts


class SystemPromptIn(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    description: str = Field("", max_length=TEXT_MAX)
    text: str = Field(min_length=1, max_length=PROMPT_MAX)

    @field_validator("text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("the system prompt is empty")
        return value


def system_prompt_out(s: SystemPrompt, used_by: list[dict], full: bool = False) -> dict:
    """A system prompt. Lists get its size and a preview; the text (up to a million characters)
    only comes with full=True."""
    text = prompt_store.text_of(db_of(s), s.text_id)
    out = library_item_out(s, used_by, characters=len(text), preview=text)
    if full:
        out["text"] = text
    return out


def editable_system_prompt(db: Session, prompt_id: int) -> SystemPrompt:
    """A system prompt that may be changed: built-in ones are locked."""
    system_prompt = get_or_404(db, SystemPrompt, prompt_id)
    if system_prompt.locked:
        raise HTTPException(
            403, "Built-in system prompts cannot be changed or deleted. Clone it to get a copy you can edit."
        )
    return system_prompt


def suites_using_system_prompts(db: Session) -> dict[int, list[dict]]:
    """system prompt id -> the suites that chose it, as {"id", "name"}."""
    usage: dict[int, list[dict]] = {}
    for suite in db.scalars(select(Suite).order_by(Suite.id)):
        if suite.config.get("system_prompt_source") == "saved" and suite.config.get("system_prompt_id"):
            usage.setdefault(suite.config["system_prompt_id"], []).append({"id": suite.id, "name": suite.name})
    return usage


@router.get("/system-prompts")
def list_system_prompts(db: SessionDep, _: ReaderUser):
    usage = suites_using_system_prompts(db)
    rows = listed_order(db.scalars(select(SystemPrompt)).all())
    return [system_prompt_out(s, usage.get(s.id, [])) for s in rows]


@router.get("/system-prompts/{prompt_id}")
def get_system_prompt(prompt_id: int, db: SessionDep, _: ReaderUser):
    usage = suites_using_system_prompts(db).get(prompt_id, [])
    return system_prompt_out(get_or_404(db, SystemPrompt, prompt_id), usage, full=True)


@router.post("/system-prompts")
def create_system_prompt(body: SystemPromptIn, db: SessionDep, user: TesterUser):
    system_prompt = SystemPrompt(
        name=body.name,
        description=body.description,
        text_id=prompt_store.store_one(db, body.text),
        created_by=user.username,
    )
    db.add(system_prompt)
    commit_revision(db, "system_prompt", system_prompt, user.username, "system prompt")
    return system_prompt_out(system_prompt, [], full=True)


@router.put("/system-prompts/{prompt_id}")
def update_system_prompt(prompt_id: int, body: SystemPromptIn, db: SessionDep, user: TesterUser):
    """Suites that chose it send the new text in their next runs; past runs keep theirs."""
    system_prompt = editable_system_prompt(db, prompt_id)
    system_prompt.name, system_prompt.description = body.name, body.description
    system_prompt.text_id = prompt_store.store_one(db, body.text)
    commit_revision(db, "system_prompt", system_prompt, user.username, "system prompt")
    return system_prompt_out(system_prompt, suites_using_system_prompts(db).get(prompt_id, []), full=True)


def system_prompt_draft(db: Session, name: str, description: str, text_id: int | None) -> dict:
    """Clone: a new system prompt for its New window, saved only by its Save (POST /system-prompts)."""
    return {
        "name": copy_name(name, set(db.scalars(select(SystemPrompt.name)))),
        "description": description or "",
        "text": prompt_store.text_of(db, text_id),
    }


@router.get("/system-prompts/{prompt_id}/clone")
def clone_system_prompt(prompt_id: int, db: SessionDep, _: TesterUser):
    """Any system prompt (built-in or not) as a draft named "<name> (copy)"...; nothing is saved."""
    source = get_or_404(db, SystemPrompt, prompt_id)
    return system_prompt_draft(db, source.name, source.description, source.text_id)


@router.get("/system-prompts/{prompt_id}/revisions")
def system_prompt_revisions(prompt_id: int, db: SessionDep, _: ReaderUser):
    """Every saved state of the system prompt, newest first: what changed, who, when, the runs that used it."""
    get_or_404(db, SystemPrompt, prompt_id)
    return revisions.listing(db, "system_prompt", prompt_id)


@router.get("/system-prompts/{prompt_id}/revisions/{number}")
def system_prompt_revision(prompt_id: int, number: int, db: SessionDep, _: ReaderUser):
    return revisions.details(db, revision_or_404(db, "system_prompt", prompt_id, number))


@router.get("/system-prompts/{prompt_id}/revisions/{number}/clone")
def clone_system_prompt_revision(prompt_id: int, number: int, db: SessionDep, _: TesterUser):
    """The system prompt as it was in this revision, as a draft; nothing is saved."""
    revision = revision_or_404(db, "system_prompt", prompt_id, number)
    return system_prompt_draft(db, revision.name, (revision.data or {}).get("description") or "", revision.text_id)


@router.delete("/system-prompts/{prompt_id}")
def delete_system_prompt(prompt_id: int, db: SessionDep, _: AdminUser):
    system_prompt = editable_system_prompt(db, prompt_id)
    used_by = suites_using_system_prompts(db).get(prompt_id, [])
    if used_by:
        raise HTTPException(
            409, f"Used by suite(s): {', '.join(u['name'] for u in used_by)}. Choose another one there first."
        )
    db.delete(system_prompt)
    revisions.forget_item(db, "system_prompt", prompt_id)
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
    # 0 = let AIPerf decide (up to 32). 8: every worker holds the prompts in memory (owner, 2026-12-05).
    workers_max: int = Field(8, ge=0, le=256)
    use_server_token_count: bool = True  # False = AIPerf tokenizes itself
    tokenizer: str = ""  # HuggingFace id, needed when the line above is off


class ServerMetricsOptions(BaseModel):
    """Which vLLM /metrics values to record during a run, and how often to read them."""

    enabled: bool = False  # off by default
    interval_s: float = Field(1.0, ge=0.2, le=60)  # how often /metrics is read during a stage
    metrics: list[str] = Field(default_factory=lambda: sorted(vllm_metrics.DEFAULT_METRICS), max_length=300)  # as saved

    @field_validator("metrics")
    @classmethod
    def clean_names(cls, value: list[str]) -> list[str]:
        return sorted({name.strip() for name in value if name.strip()})

    @model_validator(mode="after")
    def off_without_metrics(self):
        """No metric picked = nothing to record: switched off, as the suite window does."""
        if not self.metrics:
            self.enabled = False
        return self


CACHE_COUNT_MAX = 100_000  # biggest "Unique prompt counts to test" value


class SuiteConfig(BaseModel):
    engine: Literal["guidellm", "aiperf"] = "guidellm"
    guidellm: GuideLLMOptions = GuideLLMOptions()
    aiperf: AIPerfOptions = AIPerfOptions()
    api_mode: Literal["chat", "completions"] = "chat"
    # none = no system prompt; saved = one from the System prompts tab (by id); custom = typed into the suite.
    system_prompt_source: Literal["none", "saved", "custom"] = "none"
    system_prompt_id: int | None = None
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
    load_mode: Literal["prompts", "per_stream", "requests", "duration"] = "duration"
    requests_per_level: int = Field(20, ge=1, le=100000)  # used when load_mode = requests
    # A fixed number as a concurrency multiplier: each level sends factor x its concurrency,
    # at least requests_min (engines.requests_for_level). None = the number was typed in
    # (Custom, requests_per_level), as in suites saved before this existed.
    requests_factor: float | None = Field(None, ge=0.1, le=1000)
    # The multiplier never gives fewer than this; None = the number of prompts (the default).
    requests_min: int | None = Field(None, ge=1, le=100000)
    duration_seconds: int = Field(120, ge=1, le=3600)  # used when load_mode = duration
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
    # share their beginning (engines.stage_tags). Off for suites saved before it existed;
    # new suites get it from Settings -> Suite defaults (on).
    unique_prompts: bool = False
    # With unique_prompts: "Each level has different tags": new tags for every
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

    @model_validator(mode="before")
    @classmethod
    def system_prompt_choice_of_older_suites(cls, data: Any) -> Any:
        """Suites from before the choice, and AI proposals that leave it out: a chosen id = saved, a text = custom."""
        if isinstance(data, dict) and "system_prompt_source" not in data:
            return {**data, "system_prompt_source": system_prompt_source_of(data)}
        return data

    @model_validator(mode="before")
    @classmethod
    def own_prompts_unused_with_sets(cls, data: Any) -> Any:
        """With prompt sets the server fills in their texts (resolve_prompts), so prompts sent along (the suite
        window sends one stand-in per set prompt, an edited suite its resolved texts) are dropped unchecked:
        a few big sets must not hit the limit for typed prompts."""
        if isinstance(data, dict) and data.get("prompt_source") == "saved":
            return {**data, "prompts": []}
        return data

    @model_validator(mode="after")
    def system_prompt_chosen(self):
        if self.system_prompt_source == "saved" and not self.system_prompt_id:
            raise ValueError("choose a system prompt, or pick None")
        if self.system_prompt_source == "custom" and not self.system_prompt.strip():
            raise ValueError("type a system prompt, or pick None")
        return self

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


class KvCacheDefaultsIn(BaseModel):
    """Settings -> Suite defaults, KV cache filling section: a new suite's values for that load type."""

    max_tokens: int = Field(ge=1, le=32768)
    repetitions: int = Field(ge=2, le=50)  # repetition 1 only fills the cache
    cache_counts: list[int] = Field(min_length=1, max_length=20)
    cache_concurrency: int = Field(ge=1, le=10000)
    vllm: ServerMetricsOptions | None = None  # not kept: the suite defaults' one server metrics setting

    _counts = field_validator("cache_counts")(SuiteConfig.valid_counts.__func__)


class SuiteDefaultsIn(BaseModel):
    """Starting values of the "New suite" form (Settings -> Suite defaults)."""

    load_type: Literal["concurrency", "kv_cache"] = "concurrency"
    engine: Literal["guidellm", "aiperf"]
    max_tokens: int = Field(ge=1, le=32768)
    concurrency_levels: list[int] = Field(min_length=1, max_length=20)
    repetitions: int = Field(ge=1, le=50)
    vllm: ServerMetricsOptions
    unique_prompts: bool = True
    tags_per_level: bool = True
    random_order: bool = True
    kv_cache: KvCacheDefaultsIn | None = None  # missing: the saved section stays

    _levels = field_validator("concurrency_levels")(SuiteConfig.valid_levels.__func__)


def suite_defaults_out(defaults: dict) -> dict:
    """One server metrics setting for both load types (owner, 2026-12-06): the KV cache section gets the
    same one, so the suite window and the AI assistant read it there as before."""
    return {**defaults, "kv_cache": {**defaults["kv_cache"], "vllm": defaults["vllm"]}}


@router.get("/settings/suite-defaults")
def get_suite_defaults(db: SessionDep, _: ReaderUser):
    return suite_defaults_out(settings_store.get_setting(db, "suite_defaults"))


@router.put("/settings/suite-defaults")
def put_suite_defaults(body: SuiteDefaultsIn, db: SessionDep, _: AdminUser):
    values = body.model_dump(exclude_none=True)
    values.get("kv_cache", {}).pop("vllm", None)
    return suite_defaults_out(settings_store.save_setting(db, "suite_defaults", values))


class StorageIn(BaseModel):
    keep_details_days: int = Field(ge=0, le=3650)  # 0 = keep forever


def storage_out(db: Session) -> dict:
    return {
        **settings_store.get_setting(db, "storage"),
        "database": "sqlite" if config.DATABASE_URL.startswith("sqlite") else "postgresql",
        "database_size_bytes": storage.database_size_bytes(db),
        "database_version": database_version(db),  # 0001-0007, then the app version of each update
        "counts": storage.detail_counts(db),
        "pictures": dict(zip(("count", "bytes"), pictures_module.total_size(db), strict=True)),
    }


@router.get("/settings/storage")
def get_storage(db: SessionDep, _: AdminUser):
    return storage_out(db)


@router.put("/settings/storage")
def put_storage(body: StorageIn, db: SessionDep, _: AdminUser):
    settings_store.save_setting(db, "storage", body.model_dump())
    return storage_out(db)


@router.get("/settings/storage/old-runs")
def list_old_runs(db: SessionDep, _: AdminUser):
    """Runs that "Delete old runs now" would delete: finished more than the saved number of days ago."""
    days = settings_store.get_setting(db, "storage")["keep_details_days"]
    return [
        {"id": r.id, "name": r.name, "status": r.status, "finished_at": iso(r.finished_at)}
        for r in storage.old_runs(db, days, now())
    ]


class DeleteRunsIn(BaseModel):
    ids: list[int] = Field(max_length=100_000)


@router.post("/settings/storage/delete-old-runs")
def delete_old_runs(body: DeleteRunsIn, db: SessionDep, _: AdminUser):
    """Delete the runs the admin confirmed in the list. Only runs that are still old are deleted,
    so a run that changed since the list was shown is left alone."""
    days = settings_store.get_setting(db, "storage")["keep_details_days"]
    old = {r.id for r in storage.old_runs(db, days, now())}
    return {"deleted": storage.delete_runs(db, [i for i in body.ids if i in old])}


class PausesIn(BaseModel):
    """Settings -> Tasks: the longest custom task (pauses, kubectl / helm / curl), the longest
    endpoint task (one run), 0 = no limit; and what a pause does when its wait is over."""

    max_wait_minutes: int = Field(ge=0, le=100000)
    max_run_minutes: int = Field(0, ge=0, le=100000)
    # For endpoint, kubectl, helm and curl tasks without their own time; left out = keep the saved one.
    give_up_minutes: int | None = Field(None, ge=1, le=100000)
    testers_use_tools: bool = False  # testers may use kubectl / helm / curl tasks too (default: admins only)
    bash_enabled: bool | None = None  # bash tasks may be used at all; left out = keep the saved one
    testers_use_bash: bool | None = None  # testers may use bash tasks too; left out = keep the saved one
    when_over: Literal["continue", "cancel"]


def give_up_within_run_limit(minutes: int, longest: int) -> None:
    """The give-up time may not be longer than a whole run may take (Settings -> Tasks; 0 = no limit)."""
    if longest and minutes > longest:
        raise HTTPException(
            422, f"Give up after: at most {longest} minutes, the longest endpoint task time (Settings -> Tasks)"
        )


@router.get("/settings/pauses")
def get_pause_settings(db: SessionDep, _: ReaderUser):
    return settings_store.get_setting(db, "pauses")  # the New run window shows the maximum wait


@router.put("/settings/pauses")
def put_pause_settings(body: PausesIn, db: SessionDep, _: AdminUser):
    give_up_within_run_limit(body.give_up_minutes or 0, body.max_run_minutes)
    return settings_store.save_setting(db, "pauses", body.model_dump(exclude_none=True))


class PlannedTestsIn(BaseModel):
    """What to do with a planned test that was due while the app was off."""

    missed: Literal["start", "wait", "skip"]
    wait_minutes: int = Field(ge=1, le=120)


@router.get("/settings/planned-tests")
def get_planned_settings(db: SessionDep, _: AdminUser):
    return settings_store.get_setting(db, "planned_tests")


@router.put("/settings/planned-tests")
def put_planned_settings(body: PlannedTestsIn, db: SessionDep, _: AdminUser):
    return settings_store.save_setting(db, "planned_tests", body.model_dump())


class SuiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    description: str = Field("", max_length=TEXT_MAX)
    config: SuiteConfig


def suite_out_fields(s: Suite) -> dict:
    return {
        "id": s.id,
        "name": s.name,
        "description": s.description,
        "locked": bool(s.locked),
        "created_by": s.created_by,
        "created_at": iso(s.created_at),
        "updated_at": iso(s.updated_at),
    }


def suite_out(s: Suite, db: Session) -> dict:
    """One suite for its window: its own prompts and own system prompt in full. A suite of prompt sets comes
    without the texts: the window shows the sets (a set of 5,000 prompts made 4.6 MB)."""
    if s.config.get("prompt_source") == "saved":
        return brief_suite(s, db, prompt_set_sizes(db, s.config.get("prompt_set_ids") or []), with_system_prompt=True)
    return {**suite_out_fields(s), "config": prompt_store.full_config(db, resolve_prompts(db, s.config))}


def checked_suite_settings(body_config: "SuiteConfig", db: Session) -> dict:
    """The settings as sent (texts as typed), after checking them: every prompt set must exist, so must a
    chosen system prompt, and pictures need Chat completions."""
    config = body_config.model_dump()
    if config["system_prompt_source"] == "saved" and db.get(SystemPrompt, config["system_prompt_id"]) is None:
        raise HTTPException(400, f"System prompt {config['system_prompt_id']} no longer exists")
    if config["prompt_source"] == "saved":
        found = set(db.scalars(select(PromptSet.id).where(PromptSet.id.in_(config["prompt_set_ids"]))))
        missing = [i for i in config["prompt_set_ids"] if i not in found]
        if missing:
            raise HTTPException(400, f"Prompt set(s) {missing} no longer exist")
    if resolve_prompts(db, {**config, "prompt_ids": []}).get("prompt_images") and config["api_mode"] != "chat":
        raise HTTPException(
            400,
            "These prompts have pictures, which only Chat completions can send. "
            "Choose Chat completions as the API, or prompt sets without pictures.",
        )
    return config


def suite_config(body_config: "SuiteConfig", db: Session) -> dict:
    """Settings to store (scheduling.suite_to_save: texts as ids)."""
    return suite_to_save(db, checked_suite_settings(body_config, db))


@router.get("/engines")
def list_engines(_: ReaderUser):
    """Installed benchmark engines and their versions."""
    return [
        {"id": key, "label": label, "version": engines.engine_version(key)}
        for key, label in engines.ENGINE_LABELS.items()
    ]


@router.get("/suites")
def list_suites(db: SessionDep, _: ReaderUser, brief: bool = False):
    # brief=true (the lists in the browser): the prompt texts are left out and only counted; GET /suites/{id}
    # gives one suite for its window.
    rows = listed_order(db.scalars(select(Suite)).all())
    if brief:
        sizes = prompt_set_sizes(db)
        return [brief_suite(s, db, sizes) for s in rows]
    return [suite_out(s, db) for s in rows]


def prompt_set_sizes(db: Session, ids: list[int] | None = None) -> dict[int, tuple[int, int]]:
    """prompt set id -> (prompts, pictures). The database counts the prompts: their texts are not read
    (UltraChat alone is 14 MB)."""
    query = select(PromptSet.id, func.json_array_length(PromptSet.prompt_ids), PromptSet.prompt_images)
    if ids is not None:
        query = query.where(PromptSet.id.in_(ids))
    return {set_id: (count or 0, picture_count(images, count or 0)) for set_id, count, images in db.execute(query)}


def picture_count(prompt_images: list | None, prompt_count: int) -> int:
    """The pictures of a set's prompts (as pictures_per_prompt: lists past the last prompt do not count)."""
    return sum(len(pictures or []) for pictures in (prompt_images or [])[:prompt_count])


def brief_suite(
    suite: Suite, db: Session, set_sizes: dict[int, tuple[int, int]], with_system_prompt: bool = False
) -> dict:
    """A suite without its prompt texts, only counted; a suite of prompt sets is counted from set_sizes
    (no text is read). The system prompt only by its length, or in full with with_system_prompt (the
    window edits a typed one)."""
    config = {k: v for k, v in resolve_system_prompt(db, suite.config).items() if k != "prompt_images"}
    own_prompts = config.pop("prompt_ids", None) or []  # lists need no text ids
    if config.get("prompt_source") == "saved":
        # A set listed twice counts twice and a deleted set not at all, as in resolve_prompts.
        sizes = [set_sizes[i] for i in config.get("prompt_set_ids") or [] if i in set_sizes]
        prompt_count, picture_count = sum(n for n, _ in sizes), sum(p for _, p in sizes)
    else:
        prompt_count, picture_count = len(own_prompts), 0
    system_prompt = prompt_store.text_of(db, config.get("system_prompt_text_id")) if with_system_prompt else ""
    config.update(
        prompts=[],
        prompt_count=prompt_count,
        prompt_images=[],
        picture_count=picture_count,
        system_prompt=system_prompt,
    )
    return {**suite_out_fields(suite), "config": config}


@router.get("/suites/{suite_id}")
def get_suite(suite_id: int, db: SessionDep, _: ReaderUser):
    return suite_out(get_or_404(db, Suite, suite_id), db)


def editable_suite(db: Session, suite_id: int) -> Suite:
    """A suite that may be changed: built-in suites are locked."""
    suite = get_or_404(db, Suite, suite_id)
    if suite.locked:
        raise HTTPException(
            403, "Built-in test suites cannot be changed or deleted. Clone it to get a copy you can edit."
        )
    return suite


def suite_draft(db: Session, name: str, description: str, config: dict) -> dict:
    """Clone: a new suite for the New suite window (config as the window gets it), saved only by its Save
    (POST /suites). The Suite is never added to the session, so nothing is written."""
    draft = Suite(name=copy_name(name, set(db.scalars(select(Suite.name)))), description=description, config=config)
    return {key: suite_out(draft, db)[key] for key in ("name", "description", "config")}


@router.get("/suites/{suite_id}/clone")
def clone_suite(suite_id: int, db: SessionDep, _: TesterUser):
    """Any suite (built-in or not) as a draft named "<name> (copy)", "(copy 2)"...; nothing is saved."""
    source = get_or_404(db, Suite, suite_id)
    return suite_draft(db, source.name, source.description or "", dict(source.config))


@router.post("/suites")
def create_suite(body: SuiteIn, db: SessionDep, user: TesterUser):
    suite = Suite(
        name=body.name, description=body.description, config=suite_config(body.config, db), created_by=user.username
    )
    db.add(suite)
    commit_revision(db, "suite", suite, user.username, "suite")
    return suite_out(suite, db)


@router.put("/suites/{suite_id}")
def update_suite(suite_id: int, body: SuiteIn, db: SessionDep, user: TesterUser):
    suite = editable_suite(db, suite_id)
    suite.name, suite.description, suite.config = body.name, body.description, suite_config(body.config, db)
    commit_revision(db, "suite", suite, user.username, "suite")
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


def prompt_file_response(db: Session, engine: str, config: dict, concurrency: int, repetition: int) -> Response:
    """prompts.jsonl of one level and repetition as a download: real tags and the random order,
    made now and never saved; the same settings and choice always give the same file. With
    pictures: a .zip with the prompt files and the pictures (engines.stage_zip)."""
    level = f"{concurrency}-unique" if engines.is_cache_test(config) else f"level-{concurrency}"
    name = f"prompts-{level}-repetition-{repetition}"
    if config.get("prompt_images"):
        return prompt_zip_response(db, engine, config, concurrency, repetition, name + ".zip")
    name += ".jsonl"
    return StreamingResponse(  # sent line by line as it is made, never held whole
        engines.stage_file(engine, config, concurrency, repetition),
        media_type="application/jsonl",
        headers=attachment(name),
    )


def prompt_zip_response(
    db: Session, engine: str, config: dict, concurrency: int, repetition: int, name: str
) -> FileResponse:
    wanted = pictures_module.ids_of(config["prompt_images"])
    rows = db.execute(
        select(PromptImage.id, PromptImage.data, PromptImage.media_type).where(PromptImage.id.in_(wanted))
    )
    picture_data = {row.id: (row.data, row.media_type) for row in rows}
    missing = sorted(wanted - set(picture_data))
    if missing:
        raise HTTPException(400, f"Picture(s) {missing} no longer exist")
    try:
        archive = engines.stage_zip(engine, config, concurrency, repetition, picture_data)
    except ValueError as error:  # the unique copies would pass the size limit
        raise HTTPException(400, str(error)) from error
    folder = archive.parent
    return FileResponse(
        archive,
        media_type="application/zip",
        headers=attachment(name),
        background=BackgroundTask(shutil.rmtree, folder, ignore_errors=True),
    )


@router.post("/suites/command-file")
def suite_command_file(body: CommandPreviewIn, db: SessionDep, _: TesterUser):
    """The whole prompts.jsonl of one level and repetition for these settings (Show command)."""
    config = suite_with_texts(db, checked_suite_settings(body.config, db))
    return prompt_file_response(db, config["engine"], config, body.concurrency, body.repetition)


@router.post("/suites/command-preview")
def suite_command_preview(body: CommandPreviewIn, db: SessionDep, _: TesterUser):
    """The exact engine command and files these suite settings give, to run by hand."""
    config = suite_with_texts(db, checked_suite_settings(body.config, db))
    if body.endpoint_id:
        endpoint = get_or_404(db, Endpoint, body.endpoint_id)
        base_url, model, api_key = endpoint.base_url, endpoint.model or "YOUR_MODEL", endpoint.api_key
    else:
        base_url, model, api_key = "http://YOUR_SERVER:8000/v1", "YOUR_MODEL", "YOUR_API_KEY"
    # A plain def runs in a worker thread, so a big prompt file does not stall other requests.
    return asyncio.run(
        engines.preview_command(
            config["engine"],
            config,
            model,
            base_url,
            api_key,
            body.concurrency,
            body.repetition,
            picture_types={
                i: p["media_type"] for i, p in pictures_module.info(db, config.get("prompt_images")).items()
            },
        )
    )


@router.get("/suites/{suite_id}/revisions")
def suite_revisions(suite_id: int, db: SessionDep, _: ReaderUser):
    """Every saved state of the suite, newest first: what changed, who, when, the runs that used it."""
    get_or_404(db, Suite, suite_id)
    return revisions.listing(db, "suite", suite_id)


@router.get("/suites/{suite_id}/revisions/{number}")
def suite_revision(suite_id: int, number: int, db: SessionDep, _: ReaderUser):
    return revisions.details(db, revision_or_404(db, "suite", suite_id, number))


@router.get("/suites/{suite_id}/revisions/{number}/clone")
def clone_suite_revision(suite_id: int, number: int, db: SessionDep, _: TesterUser):
    """A draft with the settings of this revision (its prompt sets and saved system prompt as they are now);
    nothing is saved."""
    revision = revision_or_404(db, "suite", suite_id, number)
    description = (revision.data or {}).get("description") or ""
    return suite_draft(db, revision.name, description, revisions.suite_config(revision))


@router.delete("/suites/{suite_id}")
def delete_suite(suite_id: int, db: SessionDep, _: AdminUser):
    suite = editable_suite(db, suite_id)
    # Planned tests that can still start (planned or paused) need the suite; finished ones keep its name.
    waiting = [
        t.name
        for t in db.scalars(select(Schedule).where(Schedule.suite_id == suite_id))
        if schedule_state(t) in ("planned", "paused")
    ]
    if waiting:
        raise HTTPException(
            409, f"Used by planned test(s): {', '.join(waiting)}. Choose another suite there or delete them first."
        )
    db.delete(suite)
    revisions.forget_item(db, "suite", suite_id)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ runs


TOOL_TASKS_MAX = 10  # per side of a run


class ToolTaskIn(BaseModel):
    """A kubectl, helm or curl task: the command line after the tool's name, checked against the
    allow-list (tool_commands) when the run is made and again on the agent. A bash task: the script
    (no allow-list; who may use it is the safeguard, tool_access)."""

    tool: Literal["kubectl", "helm", "curl", "bash"]
    line: str = Field(min_length=1, max_length=tool_commands.SCRIPT_MAX)  # each tool's limit: tool_commands
    kubeconfig_id: int | None = None  # kubectl and helm: one of Settings -> Kubeconfigs; bash: optional
    # helm upgrade: a values file; kubectl apply: the YAML to apply. The agent writes it to a file
    # in the task's own folder and adds -f.
    values: str = Field("", max_length=100_000)
    # Time limit, at most the longest custom task time; None = the default (Settings -> Tasks) at its start.
    minutes: int | None = Field(None, ge=1, le=100000)
    skip_cert_check: bool = False  # curl: -k is allowed only with this
    continue_on_failure: bool = False
    name: str = Field("", max_length=LABEL_MAX)


class RunEntry(BaseModel):
    """One line of the endpoint list: an endpoint, an optional name, and request fields (kwargs)
    added on top of the suite's. The same endpoint may be added several times."""

    endpoint_id: int
    name: str = Field("", max_length=LABEL_MAX)
    fields: dict = {}
    pause_after: bool = False  # the set waits for Continue after this line's run (not the last line)
    pause_minutes: int | None = Field(None, ge=1, le=100000)  # that pause's wait; None = Settings -> Tasks
    pause_name: str = Field("", max_length=LABEL_MAX)  # that pause's name ("" = "Pause")
    continue_on_failure: bool = False  # off: when this run fails, the rest of the set is not run
    # Minutes the run keeps trying its endpoint at its start; None = the default (Settings -> Tasks).
    give_up_minutes: int | None = Field(None, ge=1, le=100000)
    # kubectl / helm / curl tasks the agent runs right before / right after this run.
    tasks_before: list["ToolTaskIn"] = Field(default=[], max_length=TOOL_TASKS_MAX)
    tasks_after: list["ToolTaskIn"] = Field(default=[], max_length=TOOL_TASKS_MAX)


class RunCreate(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    suite_id: int
    # The endpoint list, one run per entry, in order. At most 8, because Compare shows up to 8 runs.
    entries: list[RunEntry] = Field(default=[], max_length=8)
    endpoint_ids: list[int] = []  # older form: one plain entry per endpoint
    model: str = Field("", max_length=300)  # blank = the endpoint's default model
    notes: str = Field("", max_length=TEXT_MAX)
    agent_id: int | None = None  # the agent that runs it; a run without one is refused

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


def checked_tasks(db: Session, tasks: list[ToolTaskIn]) -> list[dict]:
    """The tasks as stored on the run, or 422 saying which task is refused and why."""
    longest = settings_store.get_setting(db, "pauses")["max_wait_minutes"]
    stored = []
    for task in tasks:
        title = f'Task "{task.name or task.tool}"'
        try:
            words = tool_commands.check(task.tool, task.line, task.skip_cert_check)
        except tool_commands.CommandRefused as exc:
            raise HTTPException(422, f"{title}: {exc}") from exc
        if (
            task.tool == "kubectl"
            and tool_commands.subcommand_of("kubectl", words) == "apply"
            and not task.values.strip()
        ):
            raise HTTPException(422, f"{title}: paste the YAML to apply")
        if task.tool in ("kubectl", "helm") and task.kubeconfig_id is None:
            raise HTTPException(422, f"{title}: pick a kubeconfig (Settings -> Kubeconfigs)")
        if task.kubeconfig_id is not None and not db.get(Kubeconfig, task.kubeconfig_id):
            raise HTTPException(422, f"{title}: that kubeconfig no longer exists")
        if longest and (task.minutes or 0) > longest:
            raise HTTPException(
                422, f"{title}: at most {longest} minutes, the longest custom task time (Settings -> Tasks)"
            )
        stored.append(task.model_dump())
    return stored


def tools_allowed_or_403(db: Session, user: User, tasks: list) -> None:
    """kubectl / helm / curl and bash tasks: admins, and testers when Settings -> Tasks allows each."""
    reason = tool_access.refusal(db, user.username, tasks)
    if reason:
        raise HTTPException(403, reason)


def load_entries(db: Session, body: RunCreate) -> list[dict]:
    """The endpoint list with each endpoint loaded (404 if one was deleted) and its tasks checked."""
    longest = settings_store.get_setting(db, "pauses")["max_run_minutes"]
    for entry in body.entries:
        give_up_within_run_limit(entry.give_up_minutes or 0, longest)
    return [
        {
            "endpoint": test_endpoint_or_400(db, e.endpoint_id),
            "name": e.name,
            "fields": e.fields,
            "pause_after": e.pause_after,
            "pause_minutes": e.pause_minutes,
            "pause_name": e.pause_name,
            "continue_on_failure": e.continue_on_failure,
            "give_up_minutes": e.give_up_minutes,
            "tasks_before": checked_tasks(db, e.tasks_before),
            "tasks_after": checked_tasks(db, e.tasks_after),
        }
        for e in body.entries
    ]


class RunPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=NAME_MAX)
    notes: str | None = Field(None, max_length=TEXT_MAX)


def runs_of_test(db: Session, run: Run) -> list[Run]:
    """Every run of this run's test, in order: its set, or just itself."""
    if not run.group_id:
        return [run]
    return list(db.scalars(select(Run).where(Run.group_id == run.group_id).order_by(Run.id)))


TASK_SHOWN_TO_READERS = ("tool", "name", "minutes", "continue_on_failure")
TASK_RESULT_SHOWN_TO_READERS = ("when", "index", "status", "exit_code", "seconds")


def tasks_for_reader(tasks: list[dict], keep: tuple[str, ...]) -> list[dict]:
    """Readers see what kind of task ran and how it went, not its command, YAML, values or output."""
    return [{key: task.get(key) for key in keep} | {"hidden": True} for task in tasks]


def live_for(run: Run, sees_tasks: bool) -> dict | None:
    live = dispatcher.live.get(run.id)
    if sees_tasks or not live or not str(live.get("text", "")).startswith("Task: "):
        return live
    tool = str(live["text"]).removeprefix("Task: ").split(" ")[0]
    return {**live, "text": f"Task: {tool}"}  # the command line stays hidden from readers


def run_out(
    run: Run,
    detail: bool = False,
    sees_tasks: bool = True,
    settings: dict | None = None,
    headline: dict | None = None,
    wait_reason: str | None = None,
) -> dict:
    """sees_tasks: False for readers (task commands, YAML and output are left out). settings: the few
    copied suite settings the list shows (LIST_SETTINGS), when the list did not load the whole copy."""
    config = run.config if settings is None else settings
    out = {
        "id": run.id,
        "name": run.name,
        "notes": run.notes,
        "status": run.status,
        "error": run.error,
        "suite_id": run.suite_id,
        "suite_name": run.suite_name,
        "load_type": (config or {}).get("load_type", "concurrency"),  # Runs list "Load type" column
        "load_mode": (config or {}).get("load_mode"),  # ... "Concurrency (Each prompt once)"
        "endpoint_id": run.endpoint_id,
        "endpoint_name": run.endpoint_name,
        "endpoint_url": run.endpoint_url,
        "model": run.model,
        "variant": run.variant or "",
        "group_id": run.group_id,
        "engine": (config or {}).get("engine", "builtin"),
        "engine_label": engines.engine_label(config),
        "created_by": run.created_by,
        "created_at": iso(run.created_at),
        "started_at": iso(run.started_at),
        "finished_at": iso(run.finished_at),
        "live": live_for(run, sees_tasks),
        "agent_id": run.agent_id,
        "agent_name": run.agent_name or "",
        "wait_reason": wait_reason
        if wait_reason is not None
        else (dispatcher.wait_reason(object_session(run), run) if object_session(run) else ""),
        "pause_after": bool(run.pause_after),
        "paused_at": iso(run.paused_at),
        "paused_until": iso(paused_until(run)),
        "pause_when_over": pause_when_over(run),
    }
    if detail:
        # The page shows at most 20 prompts and the start of the system prompt; Download prompts gets them all.
        out["config"] = prompt_store.page_config(object_session(run), run.config or {})
        out["system_prompt_note"] = engines.system_prompt_note(out["config"])
        out.update(run_tasks_out(run, sees_tasks))
        out["group"] = run_group_out(run)
        out["summary"] = {"top_errors": [], **(run.summary or {}), "by_concurrency": exports.summary_levels(run)}
        out["stages"] = [stage_out(s) for s in run.stages]
    else:
        headline = headline if settings is not None else run_headline(run)
        if headline:
            out["headline"] = headline
    return out


def run_tasks_out(run: Run, sees_tasks: bool) -> dict:
    tasks = {
        "tasks_before": run.tasks_before or [],
        "tasks_after": run.tasks_after or [],
        "task_results": run.task_results or [],
    }
    if not sees_tasks:
        tasks = {
            "tasks_before": tasks_for_reader(tasks["tasks_before"], TASK_SHOWN_TO_READERS),
            "tasks_after": tasks_for_reader(tasks["tasks_after"], TASK_SHOWN_TO_READERS),
            "task_results": tasks_for_reader(tasks["task_results"], TASK_RESULT_SHOWN_TO_READERS),
        }
    return tasks


def run_group_out(run: Run) -> list[dict]:
    """The other runs of the set, for the switcher on the run page."""
    if not run.group_id:
        return []
    members = runs_of_test(object_session(run), run)
    with_readings: set[int] = set()
    if members:
        ids = [r.id for r in members]
        query = select(MetricSample.run_id).where(MetricSample.run_id.in_(ids)).distinct()
        with_readings = set(object_session(run).scalars(query))
    return [
        {
            "id": r.id,
            "variant": r.variant,
            "endpoint_name": r.endpoint_name,
            "model": r.model,
            "notes": r.notes or "",
            "has_server_metrics": r.id in with_readings
            or any(level.get("server") for level in (r.summary or {}).get("by_concurrency") or []),
            "has_readings": r.id in with_readings,
            "status": r.status,
            "started_at": iso(r.started_at),
            "finished_at": iso(r.finished_at),
            "pause_after": bool(r.pause_after),
            "pause_name": r.pause_name or "",
            "paused_at": iso(r.paused_at),
            "paused_until": iso(paused_until(r)),
            "pause_when_over": pause_when_over(r),
            "pause_end": r.pause_end or "",
            "pause_ended_at": iso(r.pause_ended_at),
            "pause_ended_by": r.pause_ended_by or "",
        }
        for r in members
    ]


def stage_out(s: Stage) -> dict:
    """One stage; "server" has flat keys, as in the level summaries."""
    return {
        "id": s.id,
        "repetition": s.repetition,
        "concurrency": s.concurrency,
        "started_at": iso(s.started_at),
        "metrics": s.metrics,
        "vllm": s.vllm,
        "server": vllm_metrics.flatten(s.vllm),
        "server_restarted": bool((s.vllm or {}).get("restarted")),
    }


def run_headline(run: Run) -> dict | None:
    return headline_of(run.summary)


def headline_of(summary: dict | None) -> dict | None:
    """Headline numbers for the list: the best throughput level."""
    levels = (summary or {}).get("by_concurrency") or []
    best = max(levels, key=lambda level: level["metrics"].get("output_tokens_per_s", {}).get("mean", 0), default=None)
    if best:
        m = best["metrics"]
        return {
            "concurrency": best["concurrency"],
            "output_tokens_per_s": m.get("output_tokens_per_s", {}).get("mean"),
            "ttft_ms_p50": m.get("ttft_ms_p50", {}).get("mean"),
            "latency_ms_p95": m.get("latency_ms_p95", {}).get("mean"),
        }
    return None


def sees_tasks(user: User) -> bool:
    """Task commands, YAML and output: for testers and admins, not readers."""
    return effective_role(user) in ("tester", "admin")


# The copied suite settings the Runs list shows. The rest of the copy (prompt texts too, up to many MB
# per run) is not read for the list.
LIST_SETTINGS = ("engine", "load_type", "load_mode")
NOT_IN_LIST = (Run.config, Run.summary, Run.tasks_before, Run.tasks_after, Run.task_results, Run.entry_fields)

# What the list shows from a finished run's copied settings and summary, by run and finish time. Neither
# changes once a run has finished, so the list reads them once instead of on every call (a run's settings
# copy holds its prompts, often 100 KB or more; its summary about 20 KB; every browser asks every 3 s).
_finished_extras: dict[tuple[int, datetime], tuple[dict, dict | None]] = {}


def list_extras(db: Session, runs: list[Run]) -> dict[int, tuple[dict, dict | None]]:
    """(the LIST_SETTINGS, the headline) of each run."""
    extras = {
        run.id: _finished_extras[(run.id, run.finished_at)]
        for run in runs
        if (run.id, run.finished_at) in _finished_extras
    }
    finished_at = {run.id: run.finished_at for run in runs if run.id not in extras}
    ids = list(finished_at)
    picked = [Run.config[key].as_string().label(key) for key in LIST_SETTINGS]
    for start in range(0, len(ids), 500):
        query = select(Run.id, Run.summary, *picked).where(Run.id.in_(ids[start : start + 500]))
        for row in db.execute(query):
            extras[row.id] = (list_settings(row), headline_of(row.summary))
            if finished_at[row.id] is not None:
                _finished_extras[(row.id, finished_at[row.id])] = extras[row.id]
    return extras


def drop_unlisted_extras(listed: set[tuple[int, datetime]]) -> None:
    """Deleted runs, and the old finish of a continued run, leave the kept extras (they live for months)."""
    for key in [key for key in list(_finished_extras) if key not in listed]:
        _finished_extras.pop(key, None)


# The finished runs of the list, each as its JSON text, newest first, and what they were made from: the count of
# finished-run changes in this process, plus their number and newest id (changes made by another process).
_finished_part: dict = {"made_from": None, "rows": []}
_finished_part_lock = threading.Lock()  # one request makes it again; the others wait and use it


def list_json(run: Run, shown: bool, extras: tuple[dict, dict | None], wait_reason: str | None = None) -> bytes:
    """One run of the list, written like JSONResponse writes it."""
    out = run_out(run, sees_tasks=shown, settings=extras[0], headline=extras[1], wait_reason=wait_reason)
    return json.dumps(out, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def finished_rows(db: Session) -> list[tuple[int, bytes]]:
    """The finished runs of the list. Their list entries are the same for everyone (no live progress, wait or
    pause) and change only with a database change, so they are made again only after one."""
    counted = select(func.count(Run.id), func.max(Run.id)).where(Run.status.in_(FINISHED))
    made_from = (db_runs_changed[0], *db.execute(counted).one())
    if _finished_part["made_from"] == made_from:
        return _finished_part["rows"]
    with _finished_part_lock:
        if _finished_part["made_from"] == made_from:  # made by the request this one waited for
            return _finished_part["rows"]
        query = select(Run).options(*(defer(c) for c in NOT_IN_LIST)).where(Run.status.in_(FINISHED))
        runs = list(db.scalars(query.order_by(Run.id.desc())))
        extras = list_extras(db, runs)
        rows = [(run.id, list_json(run, True, extras[run.id])) for run in runs]
        _finished_part.update(made_from=made_from, rows=rows)
        drop_unlisted_extras({(run.id, run.finished_at) for run in runs})
        return rows


@router.get("/runs")
def list_runs(db: SessionDep, user: ReaderUser):
    # Every run: the list pages, sorts and filters in the browser, over all runs. Every open Runs page asks
    # every 3 s; the finished runs (nearly all of them) are kept ready, the others are made each time.
    shown = sees_tasks(user)
    live = set(dispatcher.live)  # a finished run with progress left over is made fresh, like the unfinished ones
    finished = [row for row in finished_rows(db) if row[0] not in live]
    fresh_query = select(Run).options(*(defer(c) for c in NOT_IN_LIST))
    fresh_query = fresh_query.where(Run.status.not_in(FINISHED) | Run.id.in_(live))
    fresh_runs = list(db.scalars(fresh_query))
    extras = list_extras(db, fresh_runs)
    waits = dispatcher.wait_reasons(db, fresh_runs)
    fresh = [(run.id, list_json(run, shown, extras[run.id], waits.get(run.id, ""))) for run in fresh_runs]
    rows = sorted([*finished, *fresh], key=lambda row: -row[0])
    return Response(b"[" + b",".join(text for _, text in rows) + b"]", media_type="application/json")


def list_settings(row) -> dict:
    return {key: getattr(row, key) for key in LIST_SETTINGS if getattr(row, key) is not None}


class RunStart(RunCreate):
    # "Save for later" in the New run window: the runs are made with status "saved" and wait,
    # out of the queue, until someone presses Run (POST /runs/{id}/start).
    save_only: bool = False


def new_runs(db: Session, body: RunStart, user: User) -> list[Run]:
    """The runs of a New run window, queued or saved (save_only), added but not yet committed."""
    suite = get_or_404(db, Suite, body.suite_id)
    tools_allowed_or_403(db, user, tool_access.entry_tasks(body.entries))
    try:
        runs = make_runs(
            db,
            suite,
            load_entries(db, body),
            body.name,
            body.model,
            body.notes,
            user.username,
            agent=run_agent_or_400(db, body.agent_id),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if body.save_only:
        for run in runs:
            run.status = "saved"
    return runs


@router.post("/runs")
def create_runs(body: RunStart, db: SessionDep, user: TesterUser):
    """Start a suite on the endpoint list: one queued run per entry (or saved, see save_only)."""
    runs = new_runs(db, body, user)
    db.commit()
    return [run_out(r) for r in runs]


@router.put("/runs/{run_id}/saved")
def replace_saved_run(run_id: int, body: RunStart, db: SessionDep, user: TesterUser):
    """Edit a run saved for later (or its set): the edited New run window replaces its runs, saved
    again or queued (save_only). They keep the old run numbers in order (owner, 2026-12-03); extra
    lines get new ones, and numbers left over when there are fewer lines are not given out again.
    Testers edit the saved runs they made; admins any."""
    old = runs_of_test(db, get_or_404(db, Run, run_id))
    if any(r.status != "saved" for r in old):
        raise HTTPException(409, "Only a run saved for later that has not started can be edited")
    if effective_role(user) != "admin" and any(r.created_by != user.username for r in old):
        raise HTTPException(403, "Testers can edit only the saved runs they made")
    runs = new_runs(db, body, user)
    old_ids = [r.id for r in old]
    for r in old:  # never started: no stages, results or readings to remove
        db.delete(r)
    db.flush()  # the old rows go first, so their numbers are free for the new ones
    keep_run_numbers(db, runs, old_ids)
    db.commit()
    return [run_out(r) for r in runs]


def keep_run_numbers(db: Session, runs: list[Run], old_ids: list[int]) -> None:
    """Give the new runs of an edited saved set the old run numbers, in order. Nothing points to the
    new runs yet (they were just made), so only their own id and the set's group_id change."""
    for run, old_id in zip(runs, old_ids, strict=False):
        run.id = old_id
    db.flush()
    if len(runs) > 1:
        for run in runs:
            run.group_id = runs[0].id
        db.flush()


@router.post("/runs/{run_id}/start")
def start_saved_run(run_id: int, db: SessionDep, user: TesterUser):
    """Run a run saved for later, or its whole set: its saved runs go in the queue, in order, with the
    settings they were saved with."""
    run = get_or_404(db, Run, run_id)
    runs = runs_of_test(db, run)
    saved = [r for r in runs if r.status == "saved"]
    if not saved:
        raise HTTPException(409, "This run is not saved for later")
    tools_allowed_or_403(db, user, [t for r in saved for t in tool_access.run_tasks(r)])
    for r in saved:
        r.status = "queued"
    db.commit()
    return [run_out(r) for r in runs]


@router.get("/runs/{run_id}/clone")
def clone_run(run_id: int, db: SessionDep, _: TesterUser, edit: bool = False):
    """What the New run window needs to start a copy of this run (or of its whole set): the name with
    " - clone" (edit: the name as it is, for editing a saved run), the suite, the notes and every line
    in order (endpoint, label, kwargs, pauses). Nothing is started; the window opens filled in."""
    run = get_or_404(db, Run, run_id)
    runs = runs_of_test(db, run)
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
                "give_up_minutes": member.give_up_minutes,
                "tasks_before": member.tasks_before or [],
                "tasks_after": member.tasks_after or [],
            }
        )
    suffix = "" if edit else " - clone"
    return {
        "name": run.name[: NAME_MAX - len(suffix)].rstrip() + suffix,
        "suite_id": suite.id if suite else None,
        "suite_changed": bool(suite and suite.updated_at and run.created_at and suite.updated_at > run.created_at),
        "notes": run.notes or "",
        "entries": entries,
        "missing_endpoints": missing,
        "agent_id": run.agent_id,
    }


@router.post("/runs/{run_id}/run-again")
def run_again(run_id: int, db: SessionDep, user: TesterUser):
    """Run the same test again in place (a run of a set: the whole set, with its pauses and tasks): the same
    runs, numbers, names and their own settings and prompts (not the suite's current ones), the same endpoints,
    models and agent. Their results are deleted first (owner, 2026-12-27; testers may, as they may start runs);
    the page warns before. Returns the first run."""
    members = runs_of_test(db, get_or_404(db, Run, run_id))
    if any(m.status in ("queued", "running", "paused") for m in members):
        raise HTTPException(409, "This test is still going: cancel it before running it again")
    if any(m.status == "saved" for m in members):
        raise HTTPException(409, "This test was saved for later: use Run now")
    tools_allowed_or_403(db, user, [t for m in members for t in tool_access.run_tasks(m)])
    for member in members:  # every check first, so a refused test keeps its results
        if not member.endpoint_id or db.get(Endpoint, member.endpoint_id) is None:
            raise HTTPException(400, f"The endpoint of run #{member.id} ({member.endpoint_name}) no longer exists")
        test_endpoint_or_400(db, member.endpoint_id)
        run_agent_or_400(db, member.agent_id)
    storage.delete_results(db, [m.id for m in members])
    for member in members:
        endpoint, agent = db.get(Endpoint, member.endpoint_id), db.get(Agent, member.agent_id)
        member.endpoint_name, member.endpoint_url = endpoint.name, endpoint.base_url
        member.agent_name = agent.name
        member.created_by, member.created_at = user.username, now()  # its tasks are checked as this user
        member.status, member.error, member.summary, member.task_results = "queued", "", None, None
        member.started_at = member.finished_at = member.paused_at = member.pause_ended_at = None
        member.pause_end, member.pause_ended_by, member.job_token_hash = "", "", ""
        if not member.pause_after:  # copied onto it when the pause before it began: not its own
            member.pause_minutes = None
    db.commit()
    return run_out(members[0])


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


class ScheduleEdit(RepeatIn):
    """Edit window: a new start time and repeat, and optionally a new name (owner, 2026-12-04)."""

    name: str | None = Field(None, min_length=1, max_length=NAME_MAX)

    @field_validator("name")
    @classmethod
    def not_blank(cls, name: str | None) -> str | None:
        if name is not None and not name.strip():
            raise ValueError("The name cannot be empty")
        return name.strip() if name is not None else None


def plan_times(body: RepeatIn) -> tuple[datetime, str]:
    """First start (UTC) and cron of a planned test. A one-off must lie in the future; a repeating
    test starts at the first cron time not before the chosen start (and not in the past)."""
    # Store UTC without tzinfo, like every other time in the database.
    run_at = as_utc(body.run_at)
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


def schedule_state(s: Schedule) -> str:
    if s.enabled:
        return "planned"
    if s.last_error.startswith("Skipped"):
        # A skipped one-off is finished; a skipped repeating test that is off was paused by someone.
        return "skipped" if s.repeat == "once" else "paused"
    if s.last_error:
        return "failed"
    if s.repeat == "once" and s.last_run_at:
        return "done"
    return "paused"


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
    return {
        "id": s.id,
        "name": s.name,
        "suite_id": s.suite_id,
        "suite_name": suite.name if suite else "(deleted suite)",
        "agent_id": s.agent_id,
        "agent_name": (db.get(Agent, s.agent_id).name if s.agent_id and db.get(Agent, s.agent_id) else ""),
        "endpoint_names": names,
        "missing_endpoints": len(entries) - len(names),
        "model": s.model,
        "notes": s.notes,
        "run_at": iso(s.run_at),
        "repeat": s.repeat,
        "cron": s.cron or "",
        "enabled": s.enabled,
        "state": schedule_state(s),
        "created_by": s.created_by,
        "last_run_at": iso(s.last_run_at),
        "last_run_ids": s.last_run_ids or [],
        "last_error": s.last_error,
    }


@router.get("/schedules")
def list_schedules(db: SessionDep, _: ReaderUser):
    """Planned tests first (soonest on top), then finished and paused ones."""
    rows = db.scalars(select(Schedule).order_by(Schedule.enabled.desc(), Schedule.run_at)).all()
    return [schedule_out(s, db) for s in rows]


@router.post("/schedules")
def create_schedule(body: ScheduleIn, db: SessionDep, user: TesterUser):
    get_or_404(db, Suite, body.suite_id)
    tools_allowed_or_403(db, user, tool_access.entry_tasks(body.entries))
    for entry in load_entries(db, body):
        endpoint = entry["endpoint"]
        if not (body.model or endpoint.model):
            raise HTTPException(400, f"Endpoint '{endpoint.name}' has no model set")
    run_at, cron = plan_times(body)
    agent = run_agent_or_400(db, body.agent_id)
    schedule = Schedule(
        agent_id=agent.id,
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
def pause_or_resume_schedule(schedule_id: int, body: SchedulePatch, db: SessionDep, user: TesterUser):
    schedule = get_or_404(db, Schedule, schedule_id)
    if body.enabled and not schedule.enabled:
        tools_allowed_or_403(db, user, tool_access.entry_tasks(schedule_entries(schedule)))
        if schedule.last_error == AGENT_REMOVED:
            raise HTTPException(400, AGENT_REMOVED)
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
def change_schedule_times(schedule_id: int, body: ScheduleEdit, db: SessionDep, user: TesterUser):
    """Edit window: a new start time and repeat, and a new name if given. The test is planned again
    (on, last error cleared); the suite and endpoints stay. Runs it already started keep their names."""
    schedule = get_or_404(db, Schedule, schedule_id)
    tools_allowed_or_403(db, user, tool_access.entry_tasks(schedule_entries(schedule)))
    if not (schedule.suite_id and db.get(Suite, schedule.suite_id)):
        raise HTTPException(400, "Its test suite was deleted, so it cannot run again. Plan a new test instead.")
    schedule.run_at, schedule.cron = plan_times(body)
    schedule.repeat = body.repeat
    if body.name is not None:
        schedule.name = body.name
    schedule.enabled, schedule.last_error = True, ""
    db.commit()
    return schedule_out(schedule, db)


@router.post("/schedules/cron-preview")
def cron_preview(body: CronPreview, _: ReaderUser):
    """The first 3 start times (UTC) of a cron expression from the chosen first start (or now,
    whichever is later): the same rule as plan_times. Or why it is not valid."""
    try:
        cron = clean_cron(body.cron)
    except ValueError as exc:
        return {"valid": False, "error": str(exc), "next": []}
    after = now()
    if body.after:
        chosen = as_utc(body.after)
        after = max(after, chosen)
    return {"valid": True, "cron": cron, "next": [iso(t) for t in next_times(cron, after - timedelta(seconds=1), 3)]}


@router.delete("/schedules/{schedule_id}")
def delete_schedule(schedule_id: int, db: SessionDep, user: TesterUser):
    """Testers delete only the planned tests they made; admins delete any."""
    schedule = get_or_404(db, Schedule, schedule_id)
    if effective_role(user) != "admin" and schedule.created_by != user.username:
        raise HTTPException(
            403, f"Only {schedule.created_by} (who planned it) or an admin can delete this planned test"
        )
    db.delete(schedule)
    db.commit()
    return {"ok": True}


@router.get("/runs/{run_id}")
def get_run(run_id: int, db: SessionDep, user: ReaderUser):
    return run_out(get_or_404(db, Run, run_id), detail=True, sees_tasks=sees_tasks(user))


@router.patch("/runs/{run_id}")
def patch_run(run_id: int, body: RunPatch, db: SessionDep, _: TesterUser):
    run = get_or_404(db, Run, run_id)
    # The runs of a set share one name and notes (each keeps its own label), so change them all.
    for each in runs_of_test(db, run):
        if body.name is not None:
            each.name = body.name
        if body.notes is not None:
            each.notes = body.notes
    db.commit()
    return run_out(run)


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: int, db: SessionDep, user: TesterUser):
    """Cancel the whole test: this run and every other run of its set that has not finished."""
    run = get_or_404(db, Run, run_id)
    dispatcher.cancel_test(db, run, user.username)
    return run_out(run)


@router.post("/runs/{run_id}/continue")
def continue_run(run_id: int, db: SessionDep, user: TesterUser):
    """Continue a run set that waits after a "Pause after" line: its next run goes back in line."""
    run = get_or_404(db, Run, run_id)
    if run.status != "paused":
        raise HTTPException(409, "This run is not waiting for Continue")
    end_pause(run, "continued", user.username)
    run.status = "queued"
    db.commit()
    return run_out(run)


@router.delete("/runs/{run_id}")
def delete_run(run_id: int, db: SessionDep, _: AdminUser):
    run = get_or_404(db, Run, run_id)
    if run.status == "running":
        raise HTTPException(409, "Cancel the run before deleting it")
    storage.delete_runs(db, [run_id])
    return {"ok": True}


@router.delete("/runs/{run_id}/test")
def delete_test(run_id: int, db: SessionDep, _: AdminUser):
    """Delete every run of this run's test (its set, or just itself), with all results."""
    runs = runs_of_test(db, get_or_404(db, Run, run_id))
    if any(run.status in ("running", "queued", "paused") for run in runs):
        raise HTTPException(409, "Cancel the test before deleting it")
    storage.delete_runs(db, [run.id for run in runs])
    return {"ok": True}


@router.get("/runs/{run_id}/samples")
def run_samples(run_id: int, db: SessionDep, _: ReaderUser, start: Annotated[int, Query(ge=0)] = 0):
    """Server gauges over time, for the timeline chart. start = how many the page already has: a running
    run's page asks only for the new ones (levels are saved in time order)."""
    query = select(MetricSample).where(MetricSample.run_id == run_id).order_by(MetricSample.t, MetricSample.id)
    return [{"t": round(row.t, 2), **row.data} for row in db.scalars(query.offset(start))]


@router.get("/runs/{run_id}/prompts-file")
def run_prompts_file(
    run_id: int,
    db: SessionDep,
    _: ReaderUser,
    concurrency: Annotated[int | None, Query(ge=1, le=CACHE_COUNT_MAX)] = None,
    repetition: Annotated[int, Query(ge=1, le=50)] = 1,
):
    """prompts.jsonl of one level and repetition for "Reproduce without the app" (default: the
    stage it shows). Made from the run's settings like Show command's Download; the tags and
    order the run itself used were never saved."""
    run = get_or_404(db, Run, run_id)
    reproduce = (run.summary or {}).get("reproduce") or {}
    concurrency = (
        concurrency or reproduce.get("level") or reproduce.get("concurrency") or engines.stage_levels(run.config)[0]
    )
    return prompt_file_response(
        db, run.config["engine"], prompt_store.full_config(db, run.config), concurrency, repetition
    )


@router.get("/runs/{run_id}/prompts")
def run_prompts(run_id: int, db: SessionDep, _: ReaderUser, first: bool = False):
    """Every prompt the run sent, one {"prompt": ...} line each, in sending order (Download prompts), read and sent
    a part at a time, never held whole. first: only the start, as a list (the run page's Prompts box when opened)."""
    config = get_or_404(db, Run, run_id).config
    if first:
        return prompt_store.first_texts(db, config)
    ids = prompt_store.prompt_ids_of(db, config)

    def lines():
        with SessionLocal() as part_db:  # the request's session closes when the route returns
            for part in prompt_store.in_parts(ids):
                for prompt in prompt_store.texts(part_db, part):
                    yield json.dumps({"prompt": prompt}) + "\n"

    return StreamingResponse(lines(), media_type="application/jsonl", headers=attachment(f"run-{run_id}-prompts.jsonl"))


@router.get("/runs/{run_id}/export")
def export_run(
    run_id: int,
    db: SessionDep,
    _: ReaderUser,
    format: Literal["csv", "pdf"] = "csv",
    kind: Literal["summary", "stages", "requests", "server", "timeline"] = "summary",
    whole_test: bool = False,
):
    """One run as CSV or PDF; whole_test: every run of its set in one file."""
    run = get_or_404(db, Run, run_id)
    runs = runs_of_test(db, run) if whole_test else [run]
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in run.name)[:60]
    name = f"run-{run.id}-{safe_name}" if len(runs) == 1 else f"test-{run.group_id}-{safe_name}"
    if format == "pdf":
        content, media, filename = exports.test_pdf(runs), "application/pdf", f"{name}.pdf"
    else:
        parts = [(each, export_rows(db, each.id, kind)) for each in runs]
        content = exports.run_csv(run, kind, parts[0][1]) if len(runs) == 1 else exports.test_csv(parts, kind)
        media, filename = "text/csv", f"{name}-{kind}.csv"
    return Response(content, media_type=media, headers=attachment(filename))


def export_rows(db: Session, run_id: int, kind: str) -> list:
    """The requests or server readings of a run, for the CSV files that list them."""
    if kind == "requests":
        # Plain rows, not objects: a big run has 100,000 rows or more, and objects cost 4x the time and memory.
        columns = [c for c in RequestResult.__table__.columns if c.name != "run_id"]
        return list(db.execute(select(*columns).where(RequestResult.run_id == run_id).order_by(RequestResult.id)))
    if kind == "timeline":
        query = select(MetricSample).where(MetricSample.run_id == run_id).order_by(MetricSample.t)
    else:
        return []
    return list(db.scalars(query))


def compared_runs(db: Session, ids: str) -> list[Run]:
    """The runs of a comparison, in the order of ids ("3,5,8"), at most 8."""
    try:
        wanted = [int(part) for part in ids.split(",") if part][:8]
    except ValueError:
        raise HTTPException(400, "ids must be numbers separated by commas") from None
    by_id = {run.id: run for run in db.scalars(select(Run).where(Run.id.in_(wanted)))}
    return [by_id[i] for i in wanted if i in by_id]


@router.get("/compare/export")
def export_compare(
    ids: str,
    db: SessionDep,
    _: ReaderUser,
    format: Literal["csv", "pdf"] = "csv",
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
def compare_runs(ids: str, db: SessionDep, _: ReaderUser):
    """Per-concurrency summaries of several runs, for the comparison page."""
    runs = compared_runs(db, ids)
    return [
        {
            "id": r.id,
            "name": r.name,
            "variant": r.variant or "",
            "model": r.model,
            "endpoint_name": r.endpoint_name,
            "engine": engines.engine_label(r.config),
            "suite_name": r.suite_name,
            "status": r.status,
            "created_at": iso(r.created_at),
            "config": {key: value for key, value in r.config.items() if key != "revision_ids"},
            "prompts_key": prompt_store.list_key(db, r.config),
            "by_concurrency": exports.summary_levels(r),
        }
        for r in runs
    ]
