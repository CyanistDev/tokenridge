"""Statistics helpers, built on Python's standard `statistics` module (no numpy needed)."""

import statistics
from collections import Counter


def percentile(sorted_values: list[float], p: int) -> float:
    """The p-th percentile (whole p, 1-99) with linear interpolation between the closest values,
    the usual method (statistics' "inclusive", the same as numpy's default)."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    return statistics.quantiles(sorted_values, n=100, method="inclusive")[p - 1]


def describe(values: list[float], prefix: str) -> dict:
    """mean / min / max / percentiles of a list, as flat keys like 'ttft_ms_p95'."""
    values = sorted(v for v in values if v is not None)
    if not values:
        return {}
    return {
        f"{prefix}_mean": sum(values) / len(values),
        f"{prefix}_min": values[0],
        f"{prefix}_p50": percentile(values, 50),
        f"{prefix}_p90": percentile(values, 90),
        f"{prefix}_p95": percentile(values, 95),
        f"{prefix}_p99": percentile(values, 99),
        f"{prefix}_max": values[-1],
    }


def mean_std(values: list[float]) -> dict:
    """Mean, sample standard deviation (0 for one value), min, max and count."""
    n = len(values)
    std = statistics.stdev(values) if n > 1 else 0.0
    return {"mean": statistics.fmean(values), "std": std, "min": min(values), "max": max(values), "n": n}


def top_errors(results: list[dict], limit: int = 5) -> list[dict]:
    counts = Counter(r["error"] for r in results if not r["ok"])
    return [{"error": text, "count": n} for text, n in counts.most_common(limit)]


def _average(rows: list[dict]) -> dict:
    """mean/std/min/max of every numeric key over a list of dicts."""
    keys = sorted({k for row in rows for k in row})
    out = {}
    for key in keys:
        numbers = [row[key] for row in rows if isinstance(row.get(key), (int, float))]
        if numbers:
            out[key] = mean_std(numbers)
    return out


def summarize_by_concurrency(stages: list[dict], cold_warm: bool = False) -> list[dict]:
    """Average the repetitions of each concurrency level.

    `stages` items look like {"concurrency": 4, "values": {request metric: number},
    "server": {vLLM metric: number}, "server_restarted": bool}. Request results (measured by the engine) and
    server metrics (reported by vLLM) are averaged and kept apart:
      {"concurrency", "repetitions", "metrics": {...requests...}, "server": {...vLLM...}}
    cold_warm (KV cache filling, where "concurrency" is the count of unique prompts): each level
    also gets "cold" (repetition 1, the cache did not hold these prompts yet) and "warm"
    (repetitions 2 and later), each {"metrics", "server"} averaged the same way.
    """
    levels: dict[int, list[dict]] = {}
    for stage in stages:
        levels.setdefault(stage["concurrency"], []).append(stage)
    summary = []
    for concurrency in sorted(levels):
        reps = levels[concurrency]
        summary.append(
            {
                "concurrency": concurrency,
                "repetitions": len(reps),
                "metrics": _average([stage["values"] for stage in reps]),
                "server": _average([stage.get("server") or {} for stage in reps]),
            }
        )
        if any(stage.get("server_restarted") for stage in reps):
            summary[-1]["server_restarted"] = True  # its server numbers count from the restart
        if cold_warm:
            for part, chosen in (
                ("cold", [s for s in reps if s.get("repetition") == 1]),
                ("warm", [s for s in reps if (s.get("repetition") or 1) > 1]),
            ):
                summary[-1][part] = {
                    "repetitions": len(chosen),
                    "metrics": _average([s["values"] for s in chosen]),
                    "server": _average([s.get("server") or {} for s in chosen]),
                }
    return summary


def split_old_level(level: dict) -> dict:
    """Runs made by older versions kept server metrics (names with ":") inside
    "metrics". Move them to "server" so every run has the same shape."""
    if "server" in level:
        return level
    metrics = {k: v for k, v in level["metrics"].items() if ":" not in k}
    server = {k: v for k, v in level["metrics"].items() if ":" in k}
    return {**level, "metrics": metrics, "server": server}
