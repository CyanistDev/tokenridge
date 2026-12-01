"""Who may use tasks between runs: kubectl, helm and curl tasks, and bash tasks.

Admins always. Testers only when Settings -> Tasks allows it, with a switch for each kind:
"Testers can use kubectl, helm and curl tasks" (testers_use_tools) and "Testers can use bash tasks"
(testers_use_bash), both off by default. Readers never. Bash tasks also need "Enable bash tasks"
(bash_enabled, off by default): while it is off, nobody may run them, admins included.

Checked when a run with such tasks is made, planned, run again or started from "saved for later",
and again when an agent takes it (a run or planned test a tester made while it was allowed fails
then, with the reason, once it is no longer allowed).
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import settings_store
from .auth import effective_role
from .db import User

NOT_ALLOWED = "Only admins may use kubectl, helm and curl tasks; an admin can allow testers in Settings -> Tasks"
BASH_NOT_ALLOWED = "Only admins may use bash tasks; an admin can allow testers in Settings -> Tasks"
BASH_OFF = "Bash tasks are turned off; an admin can turn them on in Settings -> Tasks (Enable bash tasks)"


def switch_on(db: Session, switch: str) -> bool:
    """One of the Settings -> Tasks switches (stored under "pauses")."""
    return bool(settings_store.get_setting(db, "pauses").get(switch))


def _role_of(db: Session, username: str) -> str:
    """`username` as stored on runs; planned runs carry " (planned)" after the planner's name. A user
    whose own name ends in " (planned)" (an SSO name, say) is found as such first, so the name can
    never borrow the rights of the user it ends like."""
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        user = db.scalar(select(User).where(User.username == username.removesuffix(" (planned)")))
    return effective_role(user) if user else "none"


def may_use_tools(db: Session, username: str, switch: str = "testers_use_tools") -> bool:
    role = _role_of(db, username)
    return role == "admin" or (role == "tester" and switch_on(db, switch))


def _tool(task) -> str:
    return task.get("tool") if isinstance(task, dict) else task.tool


def _tasks(entry) -> list:
    """An entry's tasks, for entries as dicts (stored planned tests) or as API models."""
    if isinstance(entry, dict):
        return [*(entry.get("tasks_before") or []), *(entry.get("tasks_after") or [])]
    return [*(getattr(entry, "tasks_before", None) or []), *(getattr(entry, "tasks_after", None) or [])]


def entry_tasks(entries: list) -> list:
    return [task for entry in entries for task in _tasks(entry)]


def run_tasks(run) -> list:
    return [*(run.tasks_before or []), *(run.tasks_after or [])]


def refusal(db: Session, username: str, tasks: list) -> str:
    """Why this user may not run these tasks, or "" when they may."""
    tools = {_tool(task) for task in tasks}
    if "bash" in tools and not switch_on(db, "bash_enabled"):
        return BASH_OFF
    if "bash" in tools and not may_use_tools(db, username, "testers_use_bash"):
        return BASH_NOT_ALLOWED
    if tools - {"bash"} and not may_use_tools(db, username, "testers_use_tools"):
        return NOT_ALLOWED
    return ""
