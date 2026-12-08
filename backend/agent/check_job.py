"""Endpoint checks on the agent: the same network path a benchmark from this agent uses.

"test" (Test connection): 1. the API lists its models, 2. a tiny chat completion answers,
3. the metrics page can be read. "server_metrics": every metric the /metrics page offers.
"kubeconfig" (Settings -> Kubeconfigs, Test): the cluster's version and what the kubeconfig may do.
"""

import asyncio
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

import httpx

from app import tls, vllm_metrics

from . import tool_task

KINDS = {"counters": "counter", "gauges": "gauge", "histograms": "histogram"}


def short(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


async def run(job: dict, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    if job["what"] == "kubeconfig":
        return await kubeconfig_test(job)
    headers = {"Authorization": f"Bearer {job['api_key']}"} if job["api_key"] else {}
    verify = tls.verify_setting(job["tls_verify"], job["ca_pems"])
    async with httpx.AsyncClient(verify=verify, transport=transport, timeout=10) as client:
        if job["what"] == "server_metrics":
            return await server_metrics(client, job["metrics_url"], vllm_metrics.metrics_headers(job))
        return await connection_test(client, job, headers)


async def server_metrics(client: httpx.AsyncClient, url: str, headers: dict) -> dict:
    try:
        response = await client.get(url, headers=headers)
        response.raise_for_status()
    except Exception as exc:
        return {"error": f"Could not read {url}: {short(exc)}"}
    snapshot = vllm_metrics.parse(response.text)
    return {"metrics": [{"name": name, "kind": KINDS[group]} for group in KINDS for name in sorted(snapshot[group])]}


async def connection_test(client: httpx.AsyncClient, job: dict, headers: dict) -> dict:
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
    base_url = job["base_url"]

    # 1. Model list.
    try:
        response = await client.get(base_url + "/models", headers=headers)
        response.raise_for_status()
        result["models"] = [m["id"] for m in response.json().get("data", [])]
        result["ok"] = True
    except Exception as exc:
        result["error"] = short(exc)

    # 2. A very small chat completion with the endpoint's model (or the first one listed).
    model = job.get("model") or (result["models"][0] if result["models"] else "")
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
            response = await client.post(base_url + "/chat/completions", json=body, headers=headers, timeout=30)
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
    try:
        response = await client.get(job["metrics_url"], headers=vllm_metrics.metrics_headers(job))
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


# ---- kubeconfig Test

KUBE_SECONDS = 20  # each command; the app waits 45 s for both
VERSION = ["version", "-o", "json", "--request-timeout=10s"]
PERMISSIONS = ["auth", "can-i", "--list", "--request-timeout=10s"]


async def kubeconfig_test(job: dict) -> dict:
    """Two fixed kubectl commands (chosen here, never by a user) in a task's sandbox: the cluster's
    version, and `auth can-i --list` (what the kubeconfig may do in its namespace)."""
    folder = Path(tempfile.mkdtemp(prefix="kube-check-"))
    try:
        ca_bundle = tool_task.ca_bundle_for_tools(folder, os.getenv("TOKENRIDGE_CA_FILE", "").strip(), job["ca_pems"])
        task = {"tool": "kubectl", "kubeconfig": job["kubeconfig"], "minutes": KUBE_SECONDS / 60}
        version, permissions = await asyncio.gather(
            *(
                tool_task.run_words(task, words, ca_bundle, lambda: None, time.monotonic())
                for words in (VERSION, PERMISSIONS)
            )
        )
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    version_ok, permissions_ok = version["status"] == "ok", permissions["status"] == "ok"
    answer, said = split_json(version["output"])
    return {
        "ok": version_ok,
        "server_version": (answer.get("serverVersion") or {}).get("gitVersion", "") if version_ok else "",
        "error": "" if version_ok else problem(version, said),
        "permissions": without_warnings(permissions["output"]) if permissions_ok else "",
        "permissions_error": "" if permissions_ok else problem(permissions, permissions["output"]),
    }


def split_json(output: str) -> tuple[dict, str]:
    """`kubectl version -o json` prints its JSON, then what it has to say (a version-skew warning, or why
    the server did not answer): the JSON as a dict ({} when there is none) and the text after it."""
    text = output.strip()
    try:
        answer, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return {}, text
    return (answer if isinstance(answer, dict) else {}), text[end:]


def without_warnings(output: str) -> str:
    return "\n".join(line for line in output.strip().splitlines() if not line.startswith("Warning:"))


def problem(result: dict, said: str) -> str:
    """Why a command failed, in kubectl's own first lines (warnings left out) when it said something."""
    if result["status"] == "stopped":
        return f"No answer within {KUBE_SECONDS} seconds"
    lines = without_warnings(said).splitlines()[:3]
    return "\n".join(lines)[:500] or result["error"]
