"""Kubeconfigs that kubectl and helm tasks use (Settings -> Kubeconfigs, admins).

A kubeconfig is stored encrypted and reaches an agent only inside the job of a task that uses it.
It is refused when it could make kubectl or helm run a program on the agent or read the agent's
files: `exec` sign-in plugins, `auth-provider`, and paths (certificate-authority, client-certificate,
client-key, tokenFile). Only inline values are allowed (`*-data`, `token`).
"""

import yaml

CONTENT_MAX = 200_000
REFUSED_KEYS = {
    "exec": "it runs a sign-in program on the agent",
    "auth-provider": "it runs a sign-in plugin on the agent",
    "tokenFile": "it reads a file on the agent (put the token itself in token:)",
    "client-certificate": "it reads a file on the agent (use client-certificate-data:)",
    "client-key": "it reads a file on the agent (use client-key-data:)",
    "certificate-authority": "it reads a file on the agent (use certificate-authority-data:)",
}


def _refused_key(node, path: str = "") -> tuple[str, str] | None:
    """The first refused key anywhere in the document, with where it is."""
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if key in REFUSED_KEYS:
                return here, REFUSED_KEYS[key]
            found = _refused_key(value, here)
            if found:
                return found
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found = _refused_key(item, f"{path}[{index}]")
            if found:
                return found
    return None


def check(text: str) -> dict:
    """Read a kubeconfig; returns {"contexts": [...], "clusters": [{"name", "server"}]}.
    Raises ValueError saying why it is refused."""
    if len(text) > CONTENT_MAX:
        raise ValueError(f"The kubeconfig is larger than {CONTENT_MAX // 1000} KB")
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Not valid YAML: {str(exc).splitlines()[0]}") from exc
    if not isinstance(document, dict):
        raise ValueError("Not a kubeconfig: expected YAML with clusters, users and contexts")
    refused = _refused_key(document)
    if refused:
        where, why = refused
        raise ValueError(f"{where} is not allowed: {why}")
    clusters = [
        {"name": str(c.get("name", "")), "server": str((c.get("cluster") or {}).get("server", ""))}
        for c in document.get("clusters") or []
        if isinstance(c, dict)
    ]
    if not clusters or not all(c["server"] for c in clusters):
        raise ValueError("Not a kubeconfig: it needs at least one cluster with a server address")
    contexts = [str(c.get("name", "")) for c in document.get("contexts") or [] if isinstance(c, dict)]
    return {"contexts": contexts, "clusters": clusters}
