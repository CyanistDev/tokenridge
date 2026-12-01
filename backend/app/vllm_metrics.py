"""Read a vLLM (Prometheus) /metrics page and turn it into per-stage numbers.

Each suite says which server metrics to record (config.vllm.metrics). CATALOG
lists the vLLM metrics the app knows, with plain-words explanations; the most
important ones are switched on by default. Any other metric the server offers
can be picked by its name too.

For one stage we take a snapshot before and after the load and report:
  counters   -> how much they grew, and the rate per second
  histograms -> mean and estimated p50/p95/p99 of only the requests in the stage
  gauges     -> average and maximum of the samples taken during the stage
"""

from urllib.parse import urlsplit

import httpx
from prometheus_client.parser import text_string_to_metric_families

PREFIXES = ("vllm:", "llamacpp:", "sglang:", "tgi_")

# Known vLLM metrics: name (as the parser reports it; counters without "_total"),
# kind, label, explanation, on by default.
CATALOG = [
    ("vllm:num_requests_running", "gauge", "Requests running", "Requests the server is working on right now.", True),
    ("vllm:num_requests_waiting", "gauge", "Requests waiting", "Requests queued because the server is full.", True),
    (
        "vllm:kv_cache_usage_perc",
        "gauge",
        "KV cache use",
        "How full the server's memory for conversations in progress is (0-1). Near 1 the server must make requests wait.",
        True,
    ),
    (
        "vllm:generation_tokens",
        "counter",
        "Output tokens",
        "Tokens the server generated; gives the server's own output tokens per second.",
        True,
    ),
    (
        "vllm:prompt_tokens",
        "counter",
        "Prompt tokens",
        "Prompt tokens the server read; gives prompt tokens per second.",
        True,
    ),
    (
        "vllm:num_preemptions",
        "counter",
        "Preemptions",
        "Times the server paused a request to free memory. Above 0 means the server is overloaded.",
        True,
    ),
    (
        "vllm:time_to_first_token_seconds",
        "histogram",
        "Time to first token (server)",
        "Seconds from the server receiving a request to its first token, measured inside the server.",
        True,
    ),
    (
        "vllm:inter_token_latency_seconds",
        "histogram",
        "Time between tokens (server)",
        "Seconds between two tokens of one answer, measured inside the server.",
        True,
    ),
    (
        "vllm:e2e_request_latency_seconds",
        "histogram",
        "Whole request (server)",
        "Seconds a request spent in the server from arrival to last token.",
        True,
    ),
    (
        "vllm:request_queue_time_seconds",
        "histogram",
        "Queue time",
        "Seconds a request waited before the server started on it.",
        True,
    ),
    (
        "vllm:request_prefill_time_seconds",
        "histogram",
        "Prefill time",
        "Seconds the server spent reading the prompt.",
        True,
    ),
    (
        "vllm:request_decode_time_seconds",
        "histogram",
        "Decode time",
        "Seconds the server spent writing the answer.",
        True,
    ),
    (
        "vllm:prefix_cache_queries",
        "counter",
        "Prefix cache lookups",
        "Prompt tokens looked up in the prefix cache.",
        True,
    ),
    (
        "vllm:prefix_cache_hits",
        "counter",
        "Prefix cache hits",
        "Prompt tokens found in the prefix cache (work saved). With lookups it gives the prefix-cache hit rate.",
        True,
    ),
    ("vllm:request_success", "counter", "Finished requests", "Requests the server finished.", False),
    (
        "vllm:request_inference_time_seconds",
        "histogram",
        "Inference time",
        "Seconds of prefill plus decode per request.",
        False,
    ),
    (
        "vllm:time_per_output_token_seconds",
        "histogram",
        "Time per output token (old name)",
        "Older name of the time between tokens.",
        False,
    ),
    (
        "vllm:request_time_per_output_token_seconds",
        "histogram",
        "Time per output token per request",
        "Average time between tokens of each request.",
        False,
    ),
    ("vllm:request_prompt_tokens", "histogram", "Prompt length", "Prompt tokens per request.", False),
    ("vllm:request_generation_tokens", "histogram", "Answer length", "Generated tokens per request.", False),
    (
        "vllm:iteration_tokens_total",
        "histogram",
        "Tokens per engine step",
        "Tokens the server handled in one step of its loop (batch size in tokens).",
        False,
    ),
    (
        "vllm:request_max_num_generation_tokens",
        "histogram",
        "Max tokens per request",
        "Largest answer length allowed per request.",
        False,
    ),
    (
        "vllm:request_params_max_tokens",
        "histogram",
        "max_tokens parameter",
        "The max_tokens value requests asked for.",
        False,
    ),
    ("vllm:request_params_n", "histogram", "n parameter", "How many answers each request asked for.", False),
]
SHARE_SUFFIX = "_perc"  # a share from 0 to 1: averaged over engines, never added up
DEFAULT_METRICS = [name for name, _, _, _, on in CATALOG if on]
# Older vLLM versions use another name for the same thing: older name -> current name.
ALIASES = {"vllm:gpu_cache_usage_perc": "vllm:kv_cache_usage_perc"}


def catalog() -> list[dict]:
    return [
        {"name": name, "kind": kind, "label": label, "explain": explain, "default": on}
        for name, kind, label, explain, on in CATALOG
    ]


def same_host(url: str, other: str) -> bool:
    """Both addresses name the same host (the port may differ: /metrics can be served on another one)."""
    return (urlsplit(url).hostname or "").lower() == (urlsplit(other).hostname or "").lower() != ""


def metrics_key(api_key: str, base_url: str, metrics_url: str) -> str:
    """The API key goes to the metrics page only on the endpoint's own host, never to another server."""
    return api_key if same_host(base_url, metrics_url) else ""


def metrics_headers(job: dict) -> dict:
    """Headers for the metrics page of a job. An app from before metrics_api_key existed sends only api_key."""
    key = job.get("metrics_api_key", job.get("api_key") or "")
    return {"Authorization": f"Bearer {key}"} if key else {}


def default_metrics_url(base_url: str) -> str:
    """http://host:8000/v1 -> http://host:8000/metrics"""
    root = base_url.rstrip("/")
    root = root.removesuffix("/v1")
    return root + "/metrics"


def parse(text: str, wanted: set[str] | None = None) -> dict:
    """Prometheus text -> {"counters": {}, "gauges": {}, "histograms": {}}.

    Only metrics named in `wanted` are kept (None = every server metric).
    Values of the same metric with different labels (one line per GPU engine, say) are added
    together; shares (gauges ending in "_perc", like KV cache use) are averaged instead.
    """
    snapshot = {"counters": {}, "gauges": {}, "histograms": {}}
    for family in text_string_to_metric_families(text):
        if not family.name.startswith(PREFIXES):
            continue
        name = ALIASES.get(family.name, family.name)
        if wanted is not None and name not in wanted:
            continue
        family.name = name
        # "_created" are just start timestamps and "_info" are config labels.
        if family.name.endswith(("_created", "_info")):
            continue
        if family.type == "counter":
            total = sum(s.value for s in family.samples if s.name.endswith("_total"))
            snapshot["counters"][family.name] = total
        elif family.type == "gauge":
            values = [s.value for s in family.samples]
            if family.name.endswith(SHARE_SUFFIX) and values:
                snapshot["gauges"][family.name] = sum(values) / len(values)
            else:
                snapshot["gauges"][family.name] = sum(values)
        elif family.type == "histogram":
            hist = {"sum": 0.0, "count": 0.0, "buckets": {}}
            for s in family.samples:
                if s.name.endswith("_sum"):
                    hist["sum"] += s.value
                elif s.name.endswith("_count"):
                    hist["count"] += s.value
                elif s.name.endswith("_bucket"):
                    le = float(s.labels["le"])
                    hist["buckets"][le] = hist["buckets"].get(le, 0.0) + s.value
            snapshot["histograms"][family.name] = hist
    return snapshot


async def scrape(client: httpx.AsyncClient, url: str, headers: dict, wanted: set[str] | None = None) -> dict | None:
    """Fetch and parse the metrics page. Returns None when it is not available."""
    try:
        response = await client.get(url, headers=headers, timeout=5.0)
        if response.status_code != 200:
            return None
        return parse(response.text, wanted)
    except Exception:
        return None


async def kv_cache_size(client: httpx.AsyncClient, url: str, headers: dict) -> dict | None:
    """The server's KV cache size from vllm:cache_config_info: {"tokens": blocks x block size,
    "prefix_caching": True/False/None}. None when /metrics cannot be read or has no such line."""
    try:
        response = await client.get(url, headers=headers, timeout=5.0)
        if response.status_code != 200:
            return None
        tokens, caching = 0, None
        for family in text_string_to_metric_families(response.text):
            if family.name not in ("vllm:cache_config_info", "vllm:cache_config"):  # "_info" is dropped for info types
                continue
            for sample in family.samples:
                blocks, block_size = sample.labels.get("num_gpu_blocks"), sample.labels.get("block_size")
                if blocks and block_size and blocks.isdigit() and block_size.isdigit():
                    tokens += int(blocks) * int(block_size)  # one line per engine: add them up
                if "enable_prefix_caching" in sample.labels:
                    caching = sample.labels["enable_prefix_caching"] == "True"
        return {"tokens": tokens, "prefix_caching": caching} if tokens else None
    except Exception:
        return None


BUSY_METRICS = {"vllm:num_requests_running", "vllm:num_requests_waiting"}


async def requests_on_server(client: httpx.AsyncClient, url: str, headers: dict) -> int | None:
    """Requests the server is still working on or has queued. None when it cannot be read
    (no /metrics page, or not a vLLM server)."""
    snapshot = await scrape(client, url, headers, BUSY_METRICS)
    if not snapshot or not snapshot["gauges"]:
        return None
    return round(sum(snapshot["gauges"].values()))


def _bucket_quantile(buckets: dict[float, float], q: float) -> float | None:
    """Estimate a quantile from cumulative histogram buckets (like PromQL histogram_quantile)."""
    edges = sorted(buckets)
    total = buckets[edges[-1]] if edges else 0
    if total <= 0:
        return None
    target = q * total
    previous_edge, previous_count = 0.0, 0.0
    for edge in edges:
        count = buckets[edge]
        if count >= target:
            if edge == float("inf"):
                return previous_edge  # beyond the last finite bucket
            if count == previous_count:
                return edge
            fraction = (target - previous_count) / (count - previous_count)
            return previous_edge + (edge - previous_edge) * fraction
        previous_edge, previous_count = edge, count
    return previous_edge


def counted_from_restart(before: dict, after: dict) -> bool:
    """A counter or histogram count that went down: the server restarted during the stage, and the
    numbers after it count from 0."""
    for name, end_value in after["counters"].items():
        if end_value < before["counters"].get(name, 0.0):
            return True
    for name, end in after["histograms"].items():
        if end["count"] < before["histograms"].get(name, {}).get("count", 0.0):
            return True
    return False


EMPTY_HISTOGRAM = {"sum": 0.0, "count": 0.0, "buckets": {}}


def stage_delta(before: dict | None, after: dict | None, samples: list[dict], duration_s: float) -> dict:
    """Server-side numbers for one stage. When the server restarted during it, its numbers count
    from the restart (from 0) and the stage is marked "restarted"."""
    if not before or not after:
        return {"available": False}
    result = {"available": True, "counters": {}, "histograms": {}, "gauges": {}}
    if counted_from_restart(before, after):
        result["restarted"] = True
        before = {"counters": {}, "histograms": {}, "gauges": {}}

    for name, end_value in after["counters"].items():
        growth = end_value - before["counters"].get(name, 0.0)
        result["counters"][name] = {
            "delta": growth,
            "per_s": growth / duration_s if duration_s > 0 else 0.0,
        }

    for name, end in after["histograms"].items():
        start = before["histograms"].get(name, EMPTY_HISTOGRAM)
        count = end["count"] - start["count"]
        if count <= 0:
            continue
        buckets = {le: v - start["buckets"].get(le, 0.0) for le, v in end["buckets"].items()}
        result["histograms"][name] = {
            "count": count,
            "mean": (end["sum"] - start["sum"]) / count,
            "p50": _bucket_quantile(buckets, 0.50),
            "p95": _bucket_quantile(buckets, 0.95),
            "p99": _bucket_quantile(buckets, 0.99),
        }

    # Prefix-cache hit rate of the stage: share of looked-up prompt tokens found in the cache.
    hits = result["counters"].get("vllm:prefix_cache_hits")
    queries = result["counters"].get("vllm:prefix_cache_queries")
    if hits and queries and queries["delta"] > 0:
        result["gauges"]["vllm:prefix_cache_hit_rate"] = {"avg": hits["delta"] / queries["delta"]}

    gauge_names = {name for sample in samples for name in sample["gauges"]}
    for name in gauge_names:
        values = [sample["gauges"][name] for sample in samples if name in sample["gauges"]]
        result["gauges"][name] = {"avg": sum(values) / len(values), "max": max(values)}
    return result


STATS_OF_KIND = {
    "counter": ("delta", "per_s"),
    "histogram": ("count", "mean", "p50", "p95", "p99"),
    "gauge": ("avg", "max"),
}


def summary_keys(names: list[str]) -> list[str]:
    """The flat keys ("vllm:metric.stat") that these catalogue metrics give in a stage, as flatten makes
    them; for CSV columns that exist even when a run has no server readings. Unknown names are left out."""
    kinds = {name: kind for name, kind, _, _, _ in CATALOG}
    keys = [f"{name}.{stat}" for name in names if name in kinds for stat in STATS_OF_KIND[kinds[name]]]
    if "vllm:prefix_cache_hits" in names and "vllm:prefix_cache_queries" in names:
        keys.append("vllm:prefix_cache_hit_rate.avg")
    return keys


def flatten(vllm: dict) -> dict:
    """Nested stage numbers -> flat {"vllm:metric.stat": value} for CSV and averaging."""
    flat = {}
    if not vllm.get("available"):
        return flat
    for group in ("counters", "histograms", "gauges"):
        for name, stats in vllm[group].items():
            for stat, value in stats.items():
                if value is not None:
                    flat[f"{name}.{stat}"] = value
    return flat
