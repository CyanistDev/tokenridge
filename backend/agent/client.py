"""The agent's calls to the app (/api/agent/...). Only outgoing HTTPS or HTTP requests."""

import asyncio
import time

import httpx

POLL_TIMEOUT_S = 45  # longer than the app holds "any work for me?" (30 s)
# A stage or result that cannot be delivered is sent again: the app keeps a run for 5 minutes
# without word from its agent, so a short network outage loses nothing.
RETRY_PAUSE_S = 2.0
RETRY_FOR_S = 240


class JobGone(Exception):
    """The app says this run's job is over (410), or no longer knows its token (401, after an app
    restart): stop the job without sending more."""


class Unauthorized(Exception):
    """The agent key is not accepted (removed, turned off, or replaced by a newer sign-up)."""


class NameInUse(Unauthorized):
    """The sign-up was refused because an agent with this name still counts as connected from another
    address: the one this agent replaces, until it signs off or has been silent for 2 minutes."""


class AppClient:
    def __init__(self, base_url: str, verify=True, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.http = httpx.AsyncClient(
            base_url=self.base_url, verify=verify, transport=transport, timeout=httpx.Timeout(60, connect=10)
        )
        self.key = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.http.aclose()

    @staticmethod
    def _bearer(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    # ---------- sign-up and work ----------

    async def register(self, signup_token: str, versions: dict, fresh: bool = True, name: str = "") -> str:
        """fresh=False: this process renews its key (the app keeps the run it is running)."""
        body = {"token": signup_token, "versions": versions, "fresh": fresh, "name": name}
        response = await self.http.post("/api/agent/register", json=body)
        if response.status_code == 409:
            raise NameInUse(response.json().get("detail", response.text))
        if response.status_code in (401, 403, 429):
            raise Unauthorized(response.json().get("detail", response.text))
        response.raise_for_status()
        self.key = response.json()["key"]
        return self.key

    async def sign_off(self) -> None:
        """Tells the app this agent is stopping, so the agent that replaces it is accepted at once."""
        if self.key:
            response = await self.http.post("/api/agent/sign-off", headers=self._bearer(self.key), timeout=5)
            response.raise_for_status()

    async def next_job(self, kind: str = "any") -> dict | None:
        response = await self.http.get(
            "/api/agent/jobs/next", params={"kind": kind}, headers=self._bearer(self.key), timeout=POLL_TIMEOUT_S
        )
        if response.status_code == 401:
            raise Unauthorized(response.text)
        if response.status_code == 204:
            return None
        response.raise_for_status()
        return response.json()

    async def check_result(self, check_id: int, result: dict) -> None:
        response = await self.http.post(
            f"/api/agent/checks/{check_id}/result", json=result, headers=self._bearer(self.key)
        )
        if response.status_code not in (204, 404):  # 404: the check timed out on the app side
            response.raise_for_status()

    # ---------- one run's calls, with its job token ----------

    async def _job_call(self, run_id: int, token: str, what: str, body: dict, retry: bool = False) -> httpx.Response:
        """One call of a run. With `retry`, a connection error or a server error (5xx) is tried again
        for up to RETRY_FOR_S."""
        give_up = time.monotonic() + RETRY_FOR_S
        while True:
            try:
                response = await self.http.post(
                    f"/api/agent/runs/{run_id}/{what}", json=body, headers=self._bearer(token)
                )
            except httpx.TransportError:
                if not retry or time.monotonic() >= give_up:
                    raise
                await asyncio.sleep(RETRY_PAUSE_S)
                continue
            if response.status_code in (401, 410):
                raise JobGone(f"run {run_id}: {response.status_code}")
            if response.status_code >= 500 and retry and time.monotonic() < give_up:
                await asyncio.sleep(RETRY_PAUSE_S)
                continue
            response.raise_for_status()
            return response

    async def progress(self, run_id: int, token: str, live: dict) -> bool:
        """Sends the live progress; True when the run was cancelled in the app."""
        response = await self._job_call(run_id, token, "progress", live)
        return bool(response.json().get("cancel"))

    async def send_stage(self, run_id: int, token: str, stage: dict) -> None:
        await self._job_call(run_id, token, "stages", stage, retry=True)

    async def task_result(self, run_id: int, token: str, result: dict) -> None:
        """What a kubectl / helm / curl task of this run did."""
        await self._job_call(run_id, token, "tasks", result, retry=True)

    async def picture(self, run_id: int, token: str, picture_id: int) -> tuple[bytes, str]:
        """One picture of this run's prompts: (the file, its media type)."""
        response = await self.http.get(f"/api/agent/runs/{run_id}/pictures/{picture_id}", headers=self._bearer(token))
        if response.status_code in (401, 410):
            raise JobGone(f"run {run_id}: {response.status_code}")
        response.raise_for_status()
        return response.content, response.headers.get("content-type", "")

    async def finish(self, run_id: int, token: str, result: dict) -> None:
        await self._job_call(run_id, token, "finish", result, retry=True)
