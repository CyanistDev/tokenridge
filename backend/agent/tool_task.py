"""One kubectl, helm, curl or bash task on the agent (New run, "Other tasks").

The command line is checked again here with the same allow-list as the app (app/tool_commands.py);
a refused line never starts. The tool starts without a shell, in a temporary folder of its own
(memory only), with a clean environment: no variable of the agent reaches it (no sign-up token, no
app address), HOME and helm's folders point into that folder (so no helm plugins exist), and the
kubeconfig is a file there (mode 600). At its time limit, or on cancel, the tool is stopped with
everything it started (app/tool_process.py); then the folder is deleted.

A bash task runs its script (`bash --noprofile --norc script.sh`) the same way. It is not checked
against an allow-list; who may add one is decided in the app (tool_access). Its PATH also ends with
/home/agent/bin, where an agent's owner can mount their own programs (last, so they cannot replace
the built-in tools).
"""

import asyncio
import contextlib
import shutil
import tempfile
import time
from pathlib import Path

import certifi

from app import tool_commands, tool_process

TOOL_PATH = "/usr/local/bin:/usr/bin:/bin"
OWN_PROGRAMS = "/home/agent/bin"  # mount a folder of programs here to call them from bash tasks
OUTPUT_MAX = 65_536  # what the run page shows of a task's output
MINUTE_S = 60.0
POLL_S = 0.2
# Always first for curl: -q ignores any .curlrc; only http(s), also after redirects; no URL globbing.
CURL_PREFIX = ["-q", "--proto", "=http,https", "--proto-redir", "=http,https", "--max-redirs", "5", "-g"]


def ca_bundle_for_tools(folder: Path, ca_file: str, app_pems: list[str]) -> Path:
    """The CAs tools trust: the public ones, the agent's own file (TOKENRIDGE_CA_FILE: a chain or
    several CAs) and the app's trusted certificates (Settings -> Trusted certificates)."""
    parts = [Path(certifi.where()).read_text()]
    if ca_file:
        parts.append(Path(ca_file).read_text())
    parts += app_pems
    bundle = folder / "tools-ca.pem"
    bundle.write_text("\n".join(part.strip() + "\n" for part in parts))
    return bundle


def _title(task: dict) -> str:
    return task.get("name") or task["tool"]


def _argv_and_env(task: dict, words: list[str], folder: Path, ca_bundle: Path) -> tuple[list[str], dict]:
    env = {
        "PATH": TOOL_PATH,
        "HOME": str(folder),
        "TMPDIR": str(folder),
        "SSL_CERT_FILE": str(ca_bundle),
        "CURL_CA_BUNDLE": str(ca_bundle),
        "NO_COLOR": "1",
    }
    tool = task["tool"]
    if tool == "curl":
        return ["curl", *CURL_PREFIX, *words], env
    if tool == "bash":
        return _bash_argv(task, folder, env), env
    kubeconfig = folder / "kubeconfig"
    kubeconfig.write_text(task.get("kubeconfig") or "")
    kubeconfig.chmod(0o600)
    env["KUBECONFIG"] = str(kubeconfig)
    argv = [tool, *words, "--kubeconfig", str(kubeconfig)]
    if tool == "kubectl" and task.get("values") and tool_commands.subcommand_of("kubectl", words) == "apply":
        manifest = folder / "manifest.yaml"
        manifest.write_text(task["values"])
        argv += ["-f", str(manifest)]
    if tool == "helm":
        for name in ("cache", "config", "data", "plugins"):
            (folder / f"helm-{name}").mkdir()
        env.update(
            HELM_CACHE_HOME=str(folder / "helm-cache"),
            HELM_CONFIG_HOME=str(folder / "helm-config"),
            HELM_DATA_HOME=str(folder / "helm-data"),
            HELM_PLUGINS=str(folder / "helm-plugins"),
        )
        if task.get("values") and words and words[0] == "upgrade":
            values = folder / "values.yaml"
            values.write_text(task["values"])
            argv += ["-f", str(values)]
    return argv, env


def _bash_argv(task: dict, folder: Path, env: dict) -> list[str]:
    env["PATH"] = f"{TOOL_PATH}:{OWN_PROGRAMS}"
    if task.get("kubeconfig"):
        kubeconfig = folder / "kubeconfig"
        kubeconfig.write_text(task["kubeconfig"])
        kubeconfig.chmod(0o600)
        env["KUBECONFIG"] = str(kubeconfig)
    script = folder / "script.sh"
    script.write_text(task["line"])
    return ["bash", "--noprofile", "--norc", str(script)]


def _failed(error: str, started_at: float) -> dict:
    return {
        "status": "failed",
        "exit_code": None,
        "seconds": round(time.monotonic() - started_at, 2),
        "output": "",
        "error": error,
    }


async def run(task: dict, ca_bundle: Path, check_cancel) -> dict:
    """Run one task; returns {status: ok|failed|stopped, exit_code, seconds, output, error}.
    `check_cancel` raises when the run is cancelled; the tool is stopped first."""
    started_at = time.monotonic()
    if task.get("problem"):
        return _failed(task["problem"], started_at)
    try:
        words = tool_commands.check(task["tool"], task["line"], bool(task.get("skip_cert_check")))
    except tool_commands.CommandRefused as exc:
        return _failed(f"Not allowed: {exc}", started_at)
    return await run_words(task, words, ca_bundle, check_cancel, started_at)


async def run_words(task: dict, words: list[str], ca_bundle: Path, check_cancel, started_at: float) -> dict:
    """Run words that are already checked (a task's line), or chosen by the app itself (the kubeconfig
    Test), in the task's own folder with a clean environment."""
    folder = Path(tempfile.mkdtemp(prefix="task-"))
    try:
        argv, env = _argv_and_env(task, words, folder, ca_bundle)
        log_path = folder / "output.log"
        with open(log_path, "wb") as log:
            started = await tool_process.start(argv, env, folder, log)
            stopped = False
            try:
                limit_s = (task.get("minutes") or 5) * MINUTE_S
                while started.process.returncode is None:
                    check_cancel()
                    if time.monotonic() - started_at >= limit_s:
                        stopped = True
                        break
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(started.process.wait()), POLL_S)
            finally:
                await tool_process.stop_all(started)
        output = log_path.read_bytes()[:OUTPUT_MAX].decode("utf-8", errors="replace")
        seconds = round(time.monotonic() - started_at, 2)
        code = started.process.returncode
        if stopped:
            minutes = task.get("minutes") or 5
            unit = "minute" if minutes == 1 else "minutes"
            error = f"Stopped at its time limit ({minutes} {unit}), with everything it started"
            return {"status": "stopped", "exit_code": code, "seconds": seconds, "output": output, "error": error}
        status = "ok" if code == 0 else "failed"
        error = "" if code == 0 else f"{_title(task)} ended with exit code {code}"
        return {"status": status, "exit_code": code, "seconds": seconds, "output": output, "error": error}
    finally:
        shutil.rmtree(folder, ignore_errors=True)
