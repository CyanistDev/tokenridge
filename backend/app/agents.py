"""Agents: sign-up tokens, agent keys and status.

An admin adds an agent and gets a sign-up token, shown once. The agent keeps that token in its
environment; every time it starts it exchanges it for a fresh agent key (the old key stops
working), so the agent stores nothing.

While SECURE_AGENTS is off (the default), the shared AGENT_SIGNUP_TOKEN from .env signs up any agent:
it names itself and is found or added by that name. With SECURE_AGENTS on,
only tokens made on the page work, and keys from the shared token stop at once.
Only SHA-256 hashes of tokens and keys are stored.
"""

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config
from .db import Agent, Run, now

SHARED_TOKEN_CREATOR = "AGENT_SIGNUP_TOKEN"  # created_by of agents that added themselves
AGENT_NAME_MAX = 50


log = logging.getLogger("tokenridge.agents")


class AgentTurnedOff(Exception):
    """The sign-up token is right, but an admin turned the agent off."""


class NameInUse(Exception):
    """An agent with this name (or token) is connected from another address."""


ONLINE_SECONDS = 120  # an agent asks for work at least every 30 s; 2 minutes of silence = offline


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _same(secret: str, stored_hash: str) -> bool:
    return bool(secret) and bool(stored_hash) and hmac.compare_digest(hash_secret(secret), stored_hash)


def create_agent(db: Session, name: str, created_by: str) -> tuple[Agent, str]:
    """A new agent and its sign-up token (shown once)."""
    token = new_secret()
    agent = Agent(name=name, created_by=created_by, signup_hash=hash_secret(token))
    db.add(agent)
    db.flush()
    return agent, token


def new_signup_token(db: Session, agent: Agent) -> str:
    """A fresh sign-up token; the old token and the agent's current key stop working."""
    token = new_secret()
    agent.signup_hash = hash_secret(token)
    agent.key_hash = ""
    db.flush()
    return token


def _is_shared_token(token: str) -> bool:
    """The shared AGENT_SIGNUP_TOKEN from .env, accepted only while SECURE_AGENTS is off."""
    shared = config.AGENT_SIGNUP_TOKEN
    return bool(shared) and not config.SECURE_AGENTS and hmac.compare_digest(token.encode(), shared.encode())


def _agent_by_name(db: Session, name: str) -> Agent:
    """The agent with this name for a shared-token sign-up: found, or added."""
    agent = db.scalar(select(Agent).where(Agent.name == name))
    if agent is None:
        agent = Agent(name=name, created_by=SHARED_TOKEN_CREATOR)
        db.add(agent)
        db.flush()
    return agent


def _agent_for_signup(db: Session, token: str, name: str) -> Agent | None:
    if _is_shared_token(token):
        # Not secure: the shared token always connects the agent by its name, even one that also has a
        # token from the page.
        return _agent_by_name(db, name or "agent")
    if not token:
        return None
    return db.scalar(select(Agent).where(Agent.signup_hash == hash_secret(token)))


def _connected_elsewhere(agent: Agent, address: str) -> bool:
    """Another machine uses this agent right now: two agents with the same name (or a copied token)
    would keep taking each other's key. A restart from the same address is fine."""
    recent = agent.last_contact_at and now() - agent.last_contact_at < timedelta(seconds=ONLINE_SECONDS)
    return bool(recent and agent.key_hash and agent.last_address and agent.last_address != address[:64])


def register(db: Session, signup_token: str, address: str, versions: dict, name: str = "") -> tuple[Agent, str]:
    """Exchange a sign-up token for a new agent key. Raises PermissionError for a wrong token.
    `name` matters only with the shared token: it picks or adds the agent."""
    name = (name or "").strip()[:AGENT_NAME_MAX]
    agent = _agent_for_signup(db, signup_token or "", name)
    if agent is None:
        raise PermissionError("Unknown sign-up token")
    if not agent.enabled:
        raise AgentTurnedOff(agent.name)
    if _connected_elsewhere(agent, address):
        log.warning('Agent sign-up refused: "%s" is already connected from another address (%s)', agent.name, address)
        raise NameInUse(agent.name)
    key = new_secret()
    agent.key_hash = hash_secret(key)
    agent.shared_key = _is_shared_token(signup_token or "")
    agent.last_contact_at = now()
    agent.last_address = address[:64]
    agent.versions = {k: str(v)[:40] for k, v in (versions or {}).items() if k in ("guidellm", "aiperf", "agent")}
    db.flush()
    return agent, key


def sign_off(db: Session, agent: Agent) -> None:
    """A stopping agent: its key stops working and it shows offline at once, so the agent that replaces
    it is not refused as "connected from another machine" (that wait is for an agent that could not
    sign off: killed or crashed)."""
    agent.key_hash = ""
    agent.last_contact_at = None
    db.flush()


def agent_for_key(db: Session, key: str) -> Agent | None:
    """The enabled agent with this key, or None."""
    if not key:
        return None
    agent = db.scalar(select(Agent).where(Agent.key_hash == hash_secret(key)))
    if agent is None or not agent.enabled or not _same(key, agent.key_hash) or needs_token(agent):
        return None
    return agent


def needs_token(agent: Agent) -> bool:
    """Signed up with the shared token, which SECURE_AGENTS no longer accepts."""
    return config.SECURE_AGENTS and agent.shared_key


def running_run_id(db: Session, agent: Agent) -> int | None:
    return db.scalar(select(Run.id).where(Run.agent_id == agent.id, Run.status == "running"))


def agent_status(db: Session, agent: Agent) -> str:
    """online | busy | offline | off | needs_token."""
    if not agent.enabled:
        return "off"
    if needs_token(agent):
        return "needs_token"
    if running_run_id(db, agent):
        return "busy"
    return "online" if contacted_lately(agent) else "offline"


def contacted_lately(agent: Agent) -> bool:
    return bool(agent.last_contact_at and now() - agent.last_contact_at <= timedelta(seconds=ONLINE_SECONDS))
