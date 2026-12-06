"""tokenridge-agent: signs up with the TokenRidge app, then keeps asking it for work.

Settings (environment):
  TOKENRIDGE_URL           the app's address as this agent reaches it, e.g. https://tokenridge.example.com
  TOKENRIDGE_AGENT_TOKEN   the agent's sign-up token: one made in Settings -> Agents, or the app's shared
                           AGENT_SIGNUP_TOKEN (works only while the app's SECURE_AGENTS is off)
  TOKENRIDGE_AGENT_NAME    optional: the name shown in Settings -> Agents when it signs up with the shared
                           token (default: the container's hostname)
  TOKENRIDGE_CA_FILE       optional: a CA certificate file to trust the app's HTTPS certificate

Two loops run side by side: one takes runs (one at a time), the other takes endpoint checks, so a
check is answered while a run is going. Nothing is stored: each start signs up again and gets a new
agent key. When stopped (docker stop, an upgrade, Ctrl+C) it signs off, so the agent that replaces it
is accepted at once.
"""

import asyncio
import contextlib
import logging
import os
import signal
import socket
import ssl
import sys
from pathlib import Path

from app import engines

from . import check_job, run_job
from .client import AppClient, NameInUse, Unauthorized

log = logging.getLogger("tokenridge.agent")

RETRY_SECONDS = 5
SIGNUP_RETRY_SECONDS = 60  # after a refused sign-up (wrong token, turned off, too many tries)
# The name is still in use by the agent this one replaces: it frees up when that one signs off, or
# 2 minutes after its last contact if it could not (killed, crashed). Owner, 2026-12-04: 30 s.
IN_USE_RETRY_SECONDS = 30
IDLE_SECONDS = 0.2  # after "nothing to do": the app normally held the question 30 s already


def settings() -> dict:
    url = os.getenv("TOKENRIDGE_URL", "").strip().rstrip("/")
    token = os.getenv("TOKENRIDGE_AGENT_TOKEN", "").strip()
    if not url or not token:
        sys.exit("Set TOKENRIDGE_URL and TOKENRIDGE_AGENT_TOKEN (Settings -> Agents in TokenRidge).")
    return {
        "url": url,
        "token": token,
        "name": os.getenv("TOKENRIDGE_AGENT_NAME", "").strip() or socket.gethostname(),
        "ca_file": os.getenv("TOKENRIDGE_CA_FILE", "").strip(),
    }


def ca_file_note(path: str) -> None:
    if path:
        log.info(
            "trusting %d certificate(s) from TOKENRIDGE_CA_FILE (the app, and helm / curl tasks)", check_ca_file(path)
        )


def check_ca_file(path: str) -> int:
    """TOKENRIDGE_CA_FILE: every certificate in it is read (a chain, or several CAs). Returns how
    many; stops the agent with a message when the file holds none."""
    try:
        text = Path(path).read_text()
        count = text.count("-----BEGIN CERTIFICATE-----")
        if count:
            ssl.create_default_context().load_verify_locations(cafile=path)
    except (OSError, ssl.SSLError, ValueError) as exc:
        sys.exit(f"TOKENRIDGE_CA_FILE {path}: cannot be read ({exc})")
    if not count:
        sys.exit(f"TOKENRIDGE_CA_FILE {path}: no certificate in it (PEM, -----BEGIN CERTIFICATE-----)")
    return count


def versions() -> dict:
    return {
        "guidellm": engines.engine_version("guidellm"),
        "aiperf": engines.engine_version("aiperf"),
        "agent": os.getenv("APP_VERSION", "").strip() or "dev",
    }


class Agent:
    def __init__(self, client: AppClient, signup_token: str, name: str = ""):
        self.client, self.signup_token = client, signup_token
        self.name = name  # used by the app only with its shared token
        self.signed_up_once = False  # the first sign-up of this process tells the app it is new
        self.signup_lock = asyncio.Lock()  # both loops may need a new key at once: get one

    async def sign_up(self) -> None:
        """Sign up until the app accepts (it may still be starting). A refused sign-up (wrong token,
        turned off) waits SIGNUP_RETRY_SECONDS, so a refused agent does not flood the app."""
        while True:
            try:
                await self.client.register(self.signup_token, versions(), fresh=not self.signed_up_once, name=self.name)
                self.signed_up_once = True
                log.info("signed up with %s", self.client.base_url)
                return
            except NameInUse as exc:
                log.warning("the app refused the sign-up: %s (trying again in %d s)", exc, IN_USE_RETRY_SECONDS)
                await asyncio.sleep(IN_USE_RETRY_SECONDS)
            except Unauthorized as exc:
                log.error("the app refused the sign-up: %s", exc)
                await asyncio.sleep(SIGNUP_RETRY_SECONDS)
            except Exception as exc:
                log.warning("cannot reach the app yet: %s", exc)
                await asyncio.sleep(RETRY_SECONDS)

    async def ask(self, kind: str) -> dict | None:
        """The next job of this kind, or None (nothing to do, or the key had to be renewed)."""
        used_key = self.client.key
        try:
            return await self.client.next_job(kind)
        except Unauthorized:
            async with self.signup_lock:
                if self.client.key == used_key:  # the other loop has not renewed it meanwhile
                    log.warning("the app no longer accepts this agent's key: signing up again")
                    await self.sign_up()
            return None

    async def run_loop(self) -> None:
        while True:
            try:
                job = await self.ask("run")
                if not job:
                    await asyncio.sleep(IDLE_SECONDS)
                else:
                    log.info("run %s started", job["run_id"])
                    await run_job.run(job, self.client)
                    log.info("run %s ended", job["run_id"])
            except Exception as exc:
                log.warning("run loop: %s", exc)
                await asyncio.sleep(RETRY_SECONDS)

    async def check_loop(self) -> None:
        """Takes checks and answers each in its own task, so "Test all" with slow endpoints still
        answers every check within the app's 30-second wait."""
        running: set[asyncio.Task] = set()
        while True:
            try:
                job = await self.ask("check")
                if not job:
                    await asyncio.sleep(IDLE_SECONDS)
                else:
                    task = asyncio.create_task(self.answer_check(job))
                    running.add(task)
                    task.add_done_callback(running.discard)
            except Exception as exc:
                log.warning("check loop: %s", exc)
                await asyncio.sleep(RETRY_SECONDS)

    async def work(self) -> None:
        await self.sign_up()
        await asyncio.gather(self.run_loop(), self.check_loop())

    async def work_until(self, stop: asyncio.Event) -> None:
        """Signs up and works until `stop` is set, then signs off. The loops are stopped first, so
        nothing signs up again with the key the sign-off ends."""
        work = asyncio.create_task(self.work())
        stopped = asyncio.create_task(stop.wait())
        await asyncio.wait({work, stopped}, return_when=asyncio.FIRST_COMPLETED)
        for task in (work, stopped):
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await work
        await self.sign_off()

    async def sign_off(self) -> None:
        try:
            await self.client.sign_off()
            log.info("signed off: stopping")
        except Exception as exc:  # the app is down too: the next agent waits up to 2 minutes
            log.warning("could not sign off (%s): stopping anyway", exc)

    async def answer_check(self, job: dict) -> None:
        try:
            await self.client.check_result(job["check_id"], await check_job.run(job))
        except Exception as exc:
            log.warning("check %s: %s", job.get("check_id"), exc)


def stop_signal() -> asyncio.Event:
    """Set when the agent is asked to stop. Python as a container's first process ignores SIGTERM
    unless it handles it, so `docker stop` would otherwise wait 10 s and kill it without a sign-off."""
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):  # Windows has no loop signal handlers
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    return stop


async def start() -> None:
    config = settings()
    ca_file_note(config["ca_file"])
    engines.remove_leftover_prompt_files()  # from a run that was stopped mid-way
    stop = stop_signal()
    async with AppClient(config["url"], verify=config["ca_file"] or True) as client:
        await Agent(client, config["token"], config["name"]).work_until(stop)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # not every "any work?" request
    asyncio.run(start())


if __name__ == "__main__":
    main()
