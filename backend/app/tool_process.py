"""Start an external program on the agent, and stop it together with everything it started.

A program starts without a shell (an argument list), in a process group of its own, with a random
marker in its environment that every child inherits. Stopping it: SIGTERM to the group, after
TERM_GRACE_S SIGKILL to the group, then SIGKILL to any process that still carries the marker (a
child that left the group, e.g. with setsid), until none is left. Linux only (/proc).
"""

import asyncio
import contextlib
import os
import secrets
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

MARKER = "TOKENRIDGE_TASK"
TERM_GRACE_S = 5.0
SWEEP_ROUNDS = 20  # a process that keeps starting children is caught within these rounds


@dataclass
class Started:
    process: asyncio.subprocess.Process
    marker: str


async def start(argv: list[str], env: dict, cwd: Path, output: BinaryIO | None) -> Started:
    """Start `argv` (no shell) in its own process group, with stdout and stderr into `output`."""
    marker = secrets.token_hex(12)
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=output if output is not None else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.STDOUT,
        cwd=cwd,
        env={**env, MARKER: marker},
        start_new_session=True,
    )
    return Started(process, marker)


def marked_pids(marker: str) -> list[int]:
    """Processes whose environment carries this marker (those of other users cannot be read)."""
    needle = f"{MARKER}={marker}".encode()
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if needle in (entry / "environ").read_bytes().split(b"\0"):
                found.append(int(entry.name))
        except OSError:  # ended meanwhile, or not ours
            continue
    return found


def session_pids(session_id: int) -> list[int]:
    """Processes in this session: the program and everything it started that did not leave it."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):  # ended meanwhile
            continue
        if fields[0] != "Z" and int(fields[3]) == session_id:
            found.append(int(entry.name))
    return found


def engine_pids(started: Started) -> list[int]:
    """Every live process of the program. Its session finds those whose marker is gone (AIPerf renames its
    processes, which overwrites their environment); the marker finds those that left the session (setsid)."""
    return sorted(set(session_pids(started.process.pid)) | set(marked_pids(started.marker)))


def _signal_group(pid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


async def stop_all(started: Started) -> None:
    """Stop the program and every process it started; returns when none is left."""
    process = started.process
    if process.returncode is None:
        _signal_group(process.pid, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), TERM_GRACE_S)
    _signal_group(process.pid, signal.SIGKILL)
    if process.returncode is None:
        await process.wait()
    for _ in range(SWEEP_ROUNDS):
        left = marked_pids(started.marker)
        if not left:
            return
        for pid in left:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        await asyncio.sleep(0.05)
