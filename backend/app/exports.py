"""CSV and PDF reports for one run, and for a comparison of several runs."""

import csv
import io
from xml.sax.saxutils import escape

from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, Line, String
from reportlab.graphics.widgets.markers import makeMarker
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import engines, stats, vllm_metrics
from .db import Run, iso

# Server-side metrics shown in the PDF: label, candidate flat keys, multiplier, decimals.
# Several candidates because vLLM renamed some metrics between versions.
SERVER_COLUMNS = [
    ("TTFT mean (ms)", ["vllm:time_to_first_token_seconds.mean"], 1000, 1),
    ("Queue mean (ms)", ["vllm:request_queue_time_seconds.mean"], 1000, 1),
    ("Prefill mean (ms)", ["vllm:request_prefill_time_seconds.mean"], 1000, 1),
    ("Decode mean (ms)", ["vllm:request_decode_time_seconds.mean"], 1000, 1),
    ("Between tokens mean (ms)", ["vllm:inter_token_latency_seconds.mean"], 1000, 2),
    ("E2E mean (ms)", ["vllm:e2e_request_latency_seconds.mean"], 1000, 1),
    ("Gen tok/s", ["vllm:generation_tokens.per_s"], 1, 1),
    ("Prompt tok/s", ["vllm:prompt_tokens.per_s"], 1, 1),
    ("Max waiting", ["vllm:num_requests_waiting.max"], 1, 0),
    ("Preemptions", ["vllm:num_preemptions.delta"], 1, 0),
    ("Max KV cache %", ["vllm:kv_cache_usage_perc.max", "vllm:gpu_cache_usage_perc.max"], 100, 1),
]

BLUE = colors.HexColor("#2563eb")
ORANGE = colors.HexColor("#d97706")
GREY = colors.HexColor("#64748b")


def summary_levels(run: Run) -> list[dict]:
    """Per-concurrency averages, request results in "metrics" and vLLM numbers in "server".
    Computed from the stages while a run is still going."""
    if run.summary:
        return [stats.split_old_level(level) for level in run.summary["by_concurrency"]]
    return stats.summarize_by_concurrency(
        [
            {
                "concurrency": s.concurrency,
                "repetition": s.repetition,
                "values": _request_values(s),
                "server": vllm_metrics.flatten(s.vllm),
            }
            for s in run.stages
        ],
        cold_warm=engines.is_cache_test(run.config),
    )


def _request_values(stage) -> dict:
    """Request metrics of a stage (older runs may hold server keys here too)."""
    return {k: v for k, v in stage.metrics.items() if ":" not in k}


# ------------------------------------------------------------------ CSV


def run_csv(run: Run, kind: str, requests: list) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    if kind == "requests":
        stage_by_id = {s.id: s for s in run.stages}
        writer.writerow(
            [
                "run_id",
                "run_name",
                "repetition",
                _level_column(run),
                "offset_s",
                "ok",
                "status_code",
                "ttft_ms",
                "latency_ms",
                "itl_ms",
                "tokens_per_s",
                "prompt_tokens",
                "completion_tokens",
                "error",
            ]
        )
        for r in requests:
            stage = stage_by_id[r.stage_id]
            writer.writerow(
                [
                    run.id,
                    run.name,
                    stage.repetition,
                    stage.concurrency,
                    round(r.offset_s, 4),
                    r.ok,
                    r.status_code,
                    r.ttft_ms,
                    r.latency_ms,
                    r.itl_ms,
                    r.tokens_per_s,
                    r.prompt_tokens,
                    r.completion_tokens,
                    r.error,
                ]
            )

    elif kind in ("stages", "server"):
        # stages = request results per stage; server = vLLM metrics per stage.
        if kind == "stages":
            rows = [_request_values(s) for s in run.stages]
        else:
            rows = [vllm_metrics.flatten(s.vllm) for s in run.stages]
        keys = _ordered_keys(rows)
        writer.writerow(["run_id", "run_name", "endpoint", "model", "repetition", _level_column(run), *keys])
        for stage, row in zip(run.stages, rows):
            writer.writerow(
                [
                    run.id,
                    run.name,
                    run.endpoint_name,
                    run.model,
                    stage.repetition,
                    stage.concurrency,
                    *[row.get(k, "") for k in keys],
                ]
            )

    else:  # summary: one row per concurrency level, mean and std over the repetitions
        levels = summary_levels(run)
        cache_test = engines.is_cache_test(run.config)
        if cache_test:
            # KV cache filling: one row for the cold repetition and one for the warm ones per count.
            levels = [
                {**level[part], "concurrency": level["concurrency"], "part": part}
                for level in levels
                for part in ("cold", "warm")
                if level.get(part, {}).get("repetitions")
            ]
        keys = _ordered_keys([level["metrics"] for level in levels])
        header = [
            "run_id",
            "run_name",
            "endpoint",
            "model",
            "suite",
            _level_column(run),
            *(["cold_or_warm"] if cache_test else []),
            "repetitions",
        ]
        for key in keys:
            header += [f"{key}_mean", f"{key}_std"]
        writer.writerow(header)
        for level in levels:
            row = [
                run.id,
                run.name,
                run.endpoint_name,
                run.model,
                run.suite_name,
                level["concurrency"],
                *([level["part"]] if cache_test else []),
                level["repetitions"],
            ]
            for key in keys:
                value = level["metrics"].get(key)
                row += [value["mean"], value["std"]] if value else ["", ""]
            writer.writerow(row)
    return buffer.getvalue()


def _level_column(run: Run) -> str:
    """Name of the level column: "unique_prompts" for KV cache filling, else "concurrency"."""
    return "unique_prompts" if engines.is_cache_test(run.config) else "concurrency"


def _ordered_keys(rows: list[dict]) -> list[str]:
    """All keys, alphabetical."""
    return sorted({k for row in rows for k in row})


# ------------------------------------------------------------------ PDF


def _cold_warm_table(levels: list[dict], kv_cache: dict | None, small, h2) -> list:
    """KV cache filling: per count, prompt tokens, share of the KV cache and the first token cold
    (repetition 1) against warm (repetitions 2+), plus the prefix-cache hit rates when recorded."""

    def value(level, part, key, where="metrics"):
        stat = (level.get(part) or {}).get(where, {}).get(key)
        return stat["mean"] if stat else None

    kv_tokens = (kv_cache or {}).get("tokens")
    rows = [
        [
            "Unique prompts",
            "Prompt tokens",
            "Share of KV cache",
            "TTFT p50 cold",
            "TTFT p50 warm",
            "Warm vs cold",
            "Cache hits cold",
            "Cache hits warm",
        ]
    ]
    for level in levels:
        cold, warm = value(level, "cold", "ttft_ms_p50"), value(level, "warm", "ttft_ms_p50")
        tokens = value(level, "cold", "prompt_tokens")
        hit_cold = value(level, "cold", "vllm:prefix_cache_hit_rate.avg", "server")
        hit_warm = value(level, "warm", "vllm:prefix_cache_hit_rate.avg", "server")
        rows.append(
            [
                level["concurrency"],
                _fmt(tokens, 0),
                f"{_fmt(tokens / kv_tokens * 100, 0)}%" if tokens and kv_tokens else "-",
                _fmt(cold),
                _fmt(warm),
                f"{(warm - cold) / cold * 100:+.0f}%" if cold and warm is not None else "-",
                f"{_fmt(hit_cold * 100, 1)}%" if hit_cold is not None else "-",
                f"{_fmt(hit_warm * 100, 1)}%" if hit_warm is not None else "-",
            ]
        )
    size = f"The server's KV cache holds {kv_tokens:,} tokens. " if kv_tokens else ""
    return [
        Paragraph("Cache filling: cold against warm", h2),
        _table(rows),
        Paragraph(
            f"{size}Cold = repetition 1 (the tagged prompts were new); warm = repetitions 2 and later with the same "
            "tagged prompts. While the server's prefix cache holds a count, warm gets its first token much sooner; "
            "where warm becomes as slow as cold, the cache is full. Times in milliseconds.",
            small,
        ),
        Spacer(1, 8),
    ]


def _server_settings(cfg: dict) -> dict:
    return {"enabled": True, "interval_s": cfg.get("scrape_interval_s", 1.0), "metrics": [], **(cfg.get("vllm") or {})}


def _server_setting_text(cfg: dict) -> str:
    settings = _server_settings(cfg)
    if not settings["enabled"]:
        return "off"
    count = f"{len(settings['metrics'])} metrics" if settings["metrics"] else "all metrics"
    return f"{count}, read every {settings['interval_s']:g} s"


def _fmt(value, decimals=1) -> str:
    return "-" if value is None else f"{value:,.{decimals}f}"


def _mean(level: dict, key: str, scale: float = 1.0, part: str = "metrics"):
    value = level[part].get(key)
    return value["mean"] * scale if value else None


def _table(rows: list[list], col_widths=None, header=True) -> Table:
    table = Table(rows, colWidths=col_widths, repeatRows=1 if header else 0)
    style = [
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1 if header else 0), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
    ]
    if header:
        style += [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ]
    else:
        style += [
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f1f5f9")),
        ]
    table.setStyle(TableStyle(style))
    return table


def _chart(
    title: str,
    y_label: str,
    series: list[tuple[str, colors.Color, list[tuple[float, float]]]],
    legend_step: int = 90,
    even_x: bool = False,
    legend_below: bool = False,
) -> Drawing:
    """Line chart with concurrency on the x axis. legend_step = room for each legend entry.
    even_x = the concurrency levels evenly spaced (1, 2, 4, 100 like the app's charts).
    legend_below = legend in rows under the plot (for many lines): the drawing grows by one
    row per line of legend, so the plot keeps its size and nothing reaches the next chart."""
    series = [s for s in series if s[2]]
    # 1. Room for the legend rows under the plot (none when the legend sits next to the title).
    per_row = max(1, (380 - 45) // legend_step)
    legend_rows = -(-len(series) // per_row) if legend_below else 0
    extra = legend_rows * 12
    drawing = Drawing(380, 210 + extra)
    drawing.add(String(40, 195 + extra, title, fontSize=10, fontName="Helvetica-Bold"))
    drawing.add(String(40, 4 + extra, f"x: concurrency    y: {y_label}", fontSize=7, fillColor=GREY))
    if not series:
        return drawing
    plot = LinePlot()
    plot.x, plot.y, plot.width, plot.height = 45, 35 + extra, 315, 140
    xs = sorted({x for _, _, points in series for x, _ in points})
    if even_x:
        # Plot each level at its position in the list, and write the level itself under it.
        position = {x: i for i, x in enumerate(xs)}
        series = [(label, color, [(position[x], y) for x, y in points]) for label, color, points in series]
        names = xs
        xs = list(range(len(xs)))
        plot.xValueAxis.labelTextFormat = lambda i: str(names[int(round(i))]) if 0 <= round(i) < len(names) else ""
    plot.data = [points for _, _, points in series]
    plot.xValueAxis.valueSteps = xs
    plot.xValueAxis.valueMin = min(xs) - 0.5
    plot.xValueAxis.valueMax = max(xs) + 0.5
    plot.xValueAxis.labels.fontSize = 7
    if not even_x:
        plot.xValueAxis.labelTextFormat = "%d"
    plot.yValueAxis.valueMin = 0
    plot.yValueAxis.labels.fontSize = 7
    plot.yValueAxis.visibleGrid = True
    plot.yValueAxis.gridStrokeColor = colors.HexColor("#e2e8f0")
    for i, (label, color, _) in enumerate(series):
        plot.lines[i].strokeColor = color
        plot.lines[i].strokeWidth = 1.5
        plot.lines[i].symbol = makeMarker("FilledCircle", size=4)
        plot.lines[i].symbol.fillColor = color
        # 2. Legend entry: next to the title, or in rows under the plot.
        if legend_below:
            x, y = 45 + (i % per_row) * legend_step, extra - 9 - (i // per_row) * 12
        else:
            x, y = 200 + i * legend_step, 195
        drawing.add(Line(x, y + 3, x + 14, y + 3, strokeColor=color, strokeWidth=2))
        drawing.add(String(x + 18, y, label, fontSize=7))
    drawing.add(plot)
    return drawing


def run_pdf(run: Run) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title=f"Benchmark run {run.id}",
    )
    styles = getSampleStyleSheet()
    h2 = styles["Heading2"]
    small = styles["BodyText"]
    small.fontSize = 8
    levels = summary_levels(run)
    cfg = run.config
    summary = run.summary or {}
    story = [Paragraph(f"TokenRidge benchmark report: {escape(run.name)}", styles["Title"])]

    # 1. What was tested.
    cache_test = engines.is_cache_test(cfg)
    if cache_test:
        load = (
            f"KV cache filling: each count of unique prompts once per repetition, count first, "
            f"at concurrency {cfg.get('cache_concurrency', 1)}"
        )
    elif cfg["load_mode"] == "duration":
        load = f"{cfg['duration_seconds']} s per level"
    elif cfg["load_mode"] == "prompts":
        load = f"each prompt once ({len(cfg['prompts'])} requests) per level"
    elif cfg["load_mode"] == "per_stream":
        load = f"each prompt x concurrency ({len(cfg['prompts'])} x level requests) per level"
    else:
        if cfg.get("requests_factor") is not None:
            load = f"{cfg['requests_factor']:g} x concurrency requests per level (at least {cfg.get('requests_min') or len(cfg['prompts'])})"
        else:
            load = f"{cfg['requests_per_level']} requests per level"
    info = [
        ["Run", f"#{run.id}  {run.name}", "Status", run.status + (f" - {run.error}" if run.error else "")],
        ["Endpoint", f"{run.endpoint_name}  ({run.endpoint_url})", "Model", run.model],
        ["Suite", run.suite_name, "Started by", run.created_by],
        ["Started", iso(run.started_at) or "-", "Finished", iso(run.finished_at) or "-"],
        [
            "Engine",
            f"{summary.get('engine_label', 'Built-in (retired)')} {summary.get('engine_version', '')}",
            "API",
            cfg["api_mode"],
        ],
        ["Load", load, "Server metrics", _server_setting_text(cfg)],
        [
            "Unique prompt counts" if cache_test else "Concurrency levels",
            ", ".join(str(c) for c in engines.stage_levels(cfg)),
            "Repetitions",
            str(cfg["repetitions"]) + (" (1 cold, the rest warm)" if cache_test else ""),
        ],
        ["Max tokens", str(cfg["max_tokens"]), "Temperature", str(cfg["temperature"])],
        ["Prompts", str(len(cfg["prompts"])), "Warm-up requests", str(cfg["warmup_requests"])],
    ]
    info = [[Paragraph(escape(str(cell)), small) for cell in row] for row in info]
    story += [_table(info, col_widths=[35 * mm, 100 * mm, 35 * mm, 95 * mm], header=False), Spacer(1, 8)]
    if run.notes:
        story += [Paragraph(f"<b>Notes:</b> {escape(run.notes)}", small), Spacer(1, 6)]

    # 2. Results measured by the app, averaged over the repetitions.
    if cache_test:
        story += _cold_warm_table(levels, summary.get("kv_cache"), small, h2)
    story.append(
        Paragraph(
            "Results by number of unique prompts (cold and warm averaged)"
            if cache_test
            else "Results by number of concurrent requests",
            h2,
        )
    )

    def pm(level, key, decimals=1):
        """'mean ± std' - the std shows how much the repeated runs differ."""
        stat = level["metrics"].get(key)
        if not stat:
            return "-"
        text = _fmt(stat["mean"], decimals)
        return f"{text} ± {_fmt(stat['std'], decimals)}" if stat["n"] > 1 else text

    rows = [
        [
            "Unique" if cache_test else "Concurrent",
            "Runs",
            "Req/s",
            "Output tok/s",
            "TTFT p50",
            "TTFT p95",
            "TTFT p99",
            "Latency p50",
            "Latency p95",
            "Latency p99",
            "Between tokens",
            "Stream tok/s",
            "Errors %",
        ]
    ]
    for level in levels:
        rows.append(
            [
                level["concurrency"],
                level["repetitions"],
                pm(level, "requests_per_s", 2),
                pm(level, "output_tokens_per_s"),
                pm(level, "ttft_ms_p50"),
                pm(level, "ttft_ms_p95"),
                _fmt(_mean(level, "ttft_ms_p99")),
                pm(level, "latency_ms_p50", 0),
                pm(level, "latency_ms_p95", 0),
                _fmt(_mean(level, "latency_ms_p99"), 0),
                _fmt(_mean(level, "itl_ms_mean"), 2),
                _fmt(_mean(level, "req_tokens_per_s_mean")),
                _fmt(_mean(level, "error_rate", 100), 2),
            ]
        )
    story += [
        _table(rows),
        Paragraph(
            "Values are the average of the repeated runs; ± is the variation between runs (standard deviation). "
            "Times are in milliseconds. TTFT = time to first token. Between tokens = pause between two tokens of "
            "one answer. Stream tok/s = speed of a single stream. p50 = typical request, p95/p99 = slow requests.",
            small,
        ),
        Spacer(1, 8),
    ]

    # 3. Charts.
    def points(key, scale=1.0):
        return [(level["concurrency"], _mean(level, key, scale)) for level in levels if _mean(level, key) is not None]

    charts = [
        [
            _chart(
                "Throughput", "output tokens / s", [("Output tok/s", BLUE, points("output_tokens_per_s"))], even_x=True
            ),
            _chart(
                "Time to first token",
                "ms",
                [("p50", BLUE, points("ttft_ms_p50")), ("p95", ORANGE, points("ttft_ms_p95"))],
                even_x=True,
            ),
        ],
        [
            _chart(
                "Request latency",
                "ms",
                [("p50", BLUE, points("latency_ms_p50")), ("p95", ORANGE, points("latency_ms_p95"))],
                even_x=True,
            ),
            _chart("Requests per second", "req / s", [("Req/s", BLUE, points("requests_per_s"))], even_x=True),
        ],
    ]
    # One table per row of charts, so the first row can stay on page 1.
    story += [Table([row]) for row in charts] + [Spacer(1, 8)]

    # 4. Server-side numbers from the vLLM metrics endpoint (kept apart from the request results).
    story.append(Paragraph("Server metrics (vLLM /metrics, mean of repetitions)", h2))
    columns = [
        column for column in SERVER_COLUMNS if any(key in level["server"] for level in levels for key in column[1])
    ]
    if columns:
        rows = [["Unique" if cache_test else "Conc."] + [label for label, *_ in columns]]
        for level in levels:
            row = [level["concurrency"]]
            for _, candidates, scale, decimals in columns:
                value = next(
                    (
                        _mean(level, key, scale, "server")
                        for key in candidates
                        if _mean(level, key, part="server") is not None
                    ),
                    None,
                )
                row.append(_fmt(value, decimals))
            rows.append(row)
        # Fit the page: a narrow level column, the rest shared; headings wrap.
        header = ParagraphStyle("header", parent=small, textColor=colors.white, fontName="Helvetica-Bold")
        rows[0] = [Paragraph(escape(str(text)), header) for text in rows[0]]
        other = (269 * mm - 16 * mm) / len(columns)
        story.append(_table(rows, col_widths=[16 * mm] + [other] * len(columns)))
    elif not _server_settings(cfg)["enabled"]:
        story.append(Paragraph("Server metrics were switched off for this suite.", small))
    else:
        story.append(Paragraph("No server metrics were available for this endpoint.", small))
    story.append(Spacer(1, 8))

    # 5. Every single stage.
    story.append(Paragraph("All stages", h2))
    rows = [
        [
            "Rep",
            "Unique" if cache_test else "Conc.",
            "Requests",
            "Errors",
            "Duration s",
            "Req/s",
            "Out tok/s",
            "TTFT p50",
            "TTFT p95",
            "Latency p50",
            "Latency p95",
            "Out tokens",
        ]
    ]
    for stage in run.stages:
        m = stage.metrics
        rows.append(
            [
                stage.repetition,
                stage.concurrency,
                m["requests"],
                m["errors"],
                _fmt(m["duration_s"], 2),
                _fmt(m["requests_per_s"], 2),
                _fmt(m["output_tokens_per_s"]),
                _fmt(m.get("ttft_ms_p50")),
                _fmt(m.get("ttft_ms_p95")),
                _fmt(m.get("latency_ms_p50"), 0),
                _fmt(m.get("latency_ms_p95"), 0),
                m["completion_tokens"],
            ]
        )
    story.append(_table(rows))

    errors = (run.summary or {}).get("top_errors") or []
    if errors:
        story += [
            Spacer(1, 8),
            Paragraph("Most common errors", h2),
            _table(
                [["Count", "Error"]] + [[e["count"], Paragraph(escape(e["error"]), small)] for e in errors],
                col_widths=[20 * mm, 245 * mm],
            ),
        ]

    reproduce = summary.get("reproduce")
    if reproduce:
        mono = ParagraphStyle("mono", parent=small, fontName="Courier", fontSize=7, leading=9)
        story += [Spacer(1, 8), Paragraph("Reproduce without the app", h2), Paragraph(escape(reproduce["note"]), small)]
        blocks = [("Command", "\n".join(part for part in (reproduce["install"], reproduce["command"]) if part))]
        blocks += list(reproduce["files"].items())
        for title, text in blocks:
            lines = text.splitlines()
            if len(lines) > 40:
                lines = lines[:40] + [f"... ({len(lines) - 40} more lines)"]
            story += [
                Spacer(1, 4),
                Paragraph(f"<b>{escape(title)}</b>", small),
                Paragraph("<br/>".join(escape(line).replace(" ", "&nbsp;") for line in lines), mono),
            ]

    doc.build(story)
    return buffer.getvalue()


# ------------------------------------------------------------------ comparison of several runs

# Same order as the app's chart colors (--series-1 to 8, light theme), so run #n has the same colour.
SERIES = [
    colors.HexColor(c) for c in ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948")
]


def run_title(run: Run) -> str:
    """Name as shown in the app: "name · label" for a run with a label."""
    return f"{run.name} · {run.variant}" if run.variant else run.name


def peak_level(levels: list[dict]) -> dict | None:
    """The concurrency level with the highest output tokens per second."""
    with_value = [level for level in levels if level["metrics"].get("output_tokens_per_s")]
    return max(with_value, key=lambda level: level["metrics"]["output_tokens_per_s"]["mean"], default=None)


def compare_csv(runs: list[Run]) -> str:
    """One row per run and concurrency level: mean and std of every request metric."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    levels_of = {run.id: summary_levels(run) for run in runs}
    keys = _ordered_keys([level["metrics"] for run in runs for level in levels_of[run.id]])
    header = ["run_id", "run_name", "label", "endpoint", "model", "suite", "engine", "concurrency", "repetitions"]
    for key in keys:
        header += [f"{key}_mean", f"{key}_std"]
    writer.writerow(header)
    for run in runs:
        for level in levels_of[run.id]:
            row = [
                run.id,
                run.name,
                run.variant or "",
                run.endpoint_name,
                run.model,
                run.suite_name,
                (run.summary or {}).get("engine_label", ""),
                level["concurrency"],
                level["repetitions"],
            ]
            for key in keys:
                value = level["metrics"].get(key)
                row += [value["mean"], value["std"]] if value else ["", ""]
            writer.writerow(row)
    return buffer.getvalue()


def compare_pdf(runs: list[Run]) -> bytes:
    """Report of a comparison: what was tested, each run at its peak level, and charts with one
    line per run. Run #n has the same colour as on the Compare page."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title="Benchmark comparison",
    )
    styles = getSampleStyleSheet()
    h2 = styles["Heading2"]
    small = ParagraphStyle("small", parent=styles["BodyText"], fontSize=8, leading=10)
    levels_of = {run.id: summary_levels(run) for run in runs}
    color_of = {run.id: SERIES[i % len(SERIES)] for i, run in enumerate(runs)}

    def run_cell(run: Run) -> Paragraph:
        """'#id name · label' with the run's colour on the id."""
        return Paragraph(
            f'<font color="{color_of[run.id].hexval().replace("0x", "#")}"><b>#{run.id}</b></font> '
            f"{escape(run_title(run))}",
            small,
        )

    story = [Paragraph("TokenRidge comparison: " + ", ".join(f"#{run.id}" for run in runs), styles["Title"])]

    # 1. What was tested.
    story.append(Paragraph("What was tested", h2))
    rows = [["Run", "Endpoint / model", "Suite", "Engine", "Concurrency", "Prompts", "Max tokens", "Status"]]
    for run in runs:
        cfg = run.config
        rows.append(
            [
                run_cell(run),
                Paragraph(f"{escape(run.endpoint_name)}<br/>{escape(run.model)}", small),
                Paragraph(escape(run.suite_name), small),
                (run.summary or {}).get("engine_label", ""),
                Paragraph(
                    ("Unique prompts " if engines.is_cache_test(cfg) else "")
                    + ", ".join(str(c) for c in engines.stage_levels(cfg)),
                    small,
                ),
                len(cfg["prompts"]),
                cfg["max_tokens"],
                run.status,
            ]
        )
    story += [
        _table(rows, col_widths=[62 * mm, 50 * mm, 38 * mm, 25 * mm, 37 * mm, 16 * mm, 21 * mm, 20 * mm]),
        Spacer(1, 8),
    ]

    # 2. Each run at its peak level (the concurrency with the highest output tokens per second).
    story.append(Paragraph("Summary: each run at its peak level", h2))
    header = ParagraphStyle("header", parent=small, textColor=colors.white, fontName="Helvetica-Bold")
    rows = [
        [
            Paragraph(text, header)
            for text in (
                "Run",
                "Peak at",
                "Output tok/s",
                "Req/s",
                "TTFT p50",
                "TTFT p99",
                "Between tokens p50",
                "Between tokens p99",
                "Latency p99",
                "Errors %",
            )
        ]
    ]
    for run in runs:
        peak = peak_level(levels_of[run.id])
        if not peak:
            rows.append([run_cell(run)] + ["-"] * 9)
            continue
        rows.append(
            [
                run_cell(run),
                f"c={peak['concurrency']}",
                _fmt(_mean(peak, "output_tokens_per_s")),
                _fmt(_mean(peak, "requests_per_s"), 2),
                _fmt(_mean(peak, "ttft_ms_p50")),
                _fmt(_mean(peak, "ttft_ms_p99")),
                _fmt(_mean(peak, "itl_ms_p50"), 2),
                _fmt(_mean(peak, "itl_ms_p99"), 2),
                _fmt(_mean(peak, "latency_ms_p99"), 0),
                _fmt(_mean(peak, "error_rate", 100), 2),
            ]
        )
    story += [
        _table(rows, col_widths=[70 * mm] + [21.6 * mm] * 9),
        Paragraph(
            "Times are in milliseconds, averaged over the repetitions. TTFT = time to first token. "
            "p50 = typical request, p99 = the slowest ones.",
            small,
        ),
        Spacer(1, 8),
    ]

    # 3. Charts: one line per run, labelled with its #id (names are in the tables above).
    def series(key, scale=1.0):
        return [
            (
                f"#{run.id}",
                color_of[run.id],
                [
                    (level["concurrency"], _mean(level, key, scale))
                    for level in levels_of[run.id]
                    if _mean(level, key) is not None
                ],
            )
            for run in runs
        ]

    charts = [
        [
            _chart(
                "Output tokens per second",
                "tok / s",
                series("output_tokens_per_s"),
                legend_step=40,
                even_x=True,
                legend_below=True,
            ),
            _chart(
                "Requests per second",
                "req / s",
                series("requests_per_s"),
                legend_step=40,
                even_x=True,
                legend_below=True,
            ),
        ],
        [
            _chart(
                "Time to first token p50", "ms", series("ttft_ms_p50"), legend_step=40, even_x=True, legend_below=True
            ),
            _chart(
                "Request latency p95", "ms", series("latency_ms_p95"), legend_step=40, even_x=True, legend_below=True
            ),
        ],
    ]
    story += [Table([row]) for row in charts]
    doc.build(story)
    return buffer.getvalue()
