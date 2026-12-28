// Compare runs: a summary of the most important numbers on top, then every metric,
// grouped in sections. A small menu on the right (it stays in place) jumps to a section.
//
// The summary follows common practice for LLM serving benchmarks (NVIDIA NIM benchmarking
// guide, MLPerf Inference): throughput, time to first token, time between tokens and
// end-to-end latency, with tail values (p99) next to typical ones (p50), plus errors.
import { ReactNode, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { Button } from "@/components/ui/button";
import { api } from "../api";
import {
  cacheNote,
  fmt,
  isCacheTest,
  levelsText,
  promptCount,
  runTitle,
  STATUS_COLOUR,
  statusLabel,
  statusOfSet,
  UNFINISHED,
} from "../format";
import { EXPLAIN } from "../texts";
import { Level, Stat, SuiteConfig } from "../types";
import {
  ChartRow,
  Delta,
  ErrorBox,
  HIGHER_IS_BETTER,
  HoverTip,
  Info,
  LineCard,
  LOWER_IS_BETTER,
  SERIES_COLORS,
  useLoad,
  vsAverage,
} from "../components";
import { describeLoad } from "./Suites";
import { useAiPage } from "../ai";

export type CompareRun = {
  id: number;
  name: string;
  variant: string;
  model: string;
  endpoint_name: string;
  suite_name: string;
  status: string;
  engine: string;
  created_at: string;
  config: SuiteConfig;
  prompts_key: string; // the same for runs that sent the same prompts in the same order
  by_concurrency: Level[];
};

// ─── Like-for-like check ────────────────────────────────────────────────────

/** Suite settings that change the results, with plain names. Left out: server metrics and the
 *  pause between stages (they do not change the numbers), and settings with a warning of their own
 *  (engine, prompts, extra request fields, max output tokens, prompt order, load type, cache tags). */
const RESULT_SETTINGS: [string, (c: SuiteConfig) => unknown][] = [
  ["concurrency levels", (c) => (c.load_type === "kv_cache" ? null : c.concurrency_levels)],
  ["what each level sends", (c) => (c.load_type === "kv_cache" ? null : c.load_mode)],
  [
    "number of requests",
    (c) => (c.load_mode === "requests" ? [c.requests_per_level, c.requests_factor, c.requests_min] : null),
  ],
  ["time per level", (c) => (c.load_mode === "duration" ? [c.duration_seconds, c.duration_end ?? "finish"] : null)],
  ["unique prompt counts", (c) => (c.load_type === "kv_cache" ? [c.cache_counts, c.cache_concurrency] : null)],
  ["repetitions", (c) => c.repetitions],
  ["warm-up requests", (c) => c.warmup_requests],
  ["temperature", (c) => c.temperature],
  ["system prompt", (c) => c.system_prompt_text_id ?? c.system_prompt],
  ["API (chat or completions)", (c) => c.api_mode],
  ["request timeout", (c) => c.request_timeout_s],
  ["tags per level", (c) => !!c.tags_per_level],
  ["engine options", (c) => c[c.engine]],
];

/** The plain names of the result-changing suite settings that are not the same in every run. */
function differentSettings(runs: CompareRun[]): string[] {
  return RESULT_SETTINGS.filter(
    ([, pick]) => new Set(runs.map((run) => JSON.stringify(pick(run.config)))).size > 1,
  ).map(([name]) => name);
}

/** One metric: where to find it, how to show it, and whether higher or lower is better. */
type Metric = {
  key: string;
  label: string;
  unit: string;
  decimals: number;
  better: "high" | "low";
  part?: "metrics" | "server";
  scale?: number;
  info?: string;
};

// Chart cards by the number of levels (two per row at 1080p): from WIDE_CARD_LEVELS on, the
// cards are wider (two per row on wide screens, one at 1280) so the number table fits; from FULL_ROW_LEVELS on,
// a table is too wide even for that and the card takes the full row.
const WIDE_CARD_LEVELS = 5;
const FULL_ROW_LEVELS = 8;

const stat = (level: Level | undefined, m: Metric): Stat | undefined => level?.[m.part ?? "metrics"]?.[m.key];
const value = (level: Level | undefined, m: Metric): number | null => {
  const s = stat(level, m);
  return s ? s.mean * (m.scale ?? 1) : null;
};

const M = (
  key: string,
  label: string,
  unit: string,
  decimals: number,
  better: "high" | "low",
  extra: Partial<Metric> = {},
): Metric => ({ key, label, unit, decimals, better, ...extra });

export const SECTIONS: { id: string; title: string; info: string; metrics: Metric[] }[] = [
  {
    id: "throughput",
    title: "Throughput",
    info: EXPLAIN.throughput,
    metrics: [
      M("output_tokens_per_s", "Output tokens per second", "tok/s", 1, "high", { info: EXPLAIN.throughput }),
      M("total_tokens_per_s", "Total tokens per second (prompt + output)", "tok/s", 1, "high"),
      M("requests_per_s", "Requests per second", "req/s", 2, "high", { info: EXPLAIN.rps }),
    ],
  },
  {
    id: "ttft",
    title: "Time to first token",
    info: EXPLAIN.ttft,
    metrics: [
      M("ttft_ms_p50", "Time to first token p50 (typical)", "ms", 1, "low", { info: EXPLAIN.ttft }),
      M("ttft_ms_p95", "Time to first token p95", "ms", 1, "low"),
      M("ttft_ms_p99", "Time to first token p99 (slowest)", "ms", 1, "low", { info: EXPLAIN.percentiles }),
      M("ttft_ms_mean", "Time to first token mean", "ms", 1, "low"),
    ],
  },
  {
    id: "itl",
    title: "Time between tokens",
    info: EXPLAIN.itl,
    metrics: [
      M("itl_ms_p50", "Time between tokens p50", "ms", 2, "low", { info: EXPLAIN.itl }),
      M("itl_ms_p95", "Time between tokens p95", "ms", 2, "low"),
      M("itl_ms_p99", "Time between tokens p99", "ms", 2, "low"),
      M("itl_ms_mean", "Time between tokens mean", "ms", 2, "low"),
    ],
  },
  {
    id: "latency",
    title: "Request latency",
    info: EXPLAIN.latency,
    metrics: [
      M("latency_ms_p50", "Request latency p50", "ms", 0, "low", { info: EXPLAIN.latency }),
      M("latency_ms_p95", "Request latency p95", "ms", 0, "low"),
      M("latency_ms_p99", "Request latency p99", "ms", 0, "low"),
      M("latency_ms_mean", "Request latency mean", "ms", 0, "low"),
    ],
  },
  {
    id: "stream",
    title: "Speed of one stream",
    info: EXPLAIN.stream,
    metrics: [
      M("req_tokens_per_s_mean", "Single-stream speed mean", "tok/s", 1, "high", { info: EXPLAIN.stream }),
      M("req_tokens_per_s_p50", "Single-stream speed p50", "tok/s", 1, "high"),
    ],
  },
  {
    id: "errors",
    title: "Errors and tokens",
    info: EXPLAIN.errors,
    metrics: [
      M("error_rate", "Error rate", "%", 2, "low", { scale: 100, info: EXPLAIN.errors }),
      M("requests", "Requests per stage", "requests", 0, "high", { info: EXPLAIN.stage }),
      M("prompt_tokens", "Prompt tokens per stage", "tokens", 0, "high"),
      M("completion_tokens", "Output tokens per stage", "tokens", 0, "high"),
    ],
  },
  {
    id: "server",
    title: "vLLM server metrics",
    info: EXPLAIN.server,
    metrics: [
      M("vllm:generation_tokens.per_s", "Server output tokens per second", "tok/s", 1, "high", { part: "server" }),
      M("vllm:prompt_tokens.per_s", "Server prompt tokens per second", "tok/s", 1, "high", { part: "server" }),
      M("vllm:time_to_first_token_seconds.mean", "Server time to first token (mean)", "ms", 1, "low", {
        part: "server",
        scale: 1000,
      }),
      M("vllm:inter_token_latency_seconds.mean", "Server time between tokens (mean)", "ms", 2, "low", {
        part: "server",
        scale: 1000,
      }),
      M("vllm:e2e_request_latency_seconds.mean", "Server whole-request time (mean)", "ms", 0, "low", {
        part: "server",
        scale: 1000,
      }),
      M("vllm:request_queue_time_seconds.mean", "Server queue time (mean)", "ms", 2, "low", {
        part: "server",
        scale: 1000,
        info: EXPLAIN.queue,
      }),
      M("vllm:request_prefill_time_seconds.mean", "Server prefill time (mean)", "ms", 1, "low", {
        part: "server",
        scale: 1000,
      }),
      M("vllm:request_decode_time_seconds.mean", "Server decode time (mean)", "ms", 0, "low", {
        part: "server",
        scale: 1000,
      }),
      M("vllm:prefix_cache_hit_rate.avg", "Prefix-cache hit rate", "%", 1, "high", {
        part: "server",
        scale: 100,
        info: 'Share of the prompt tokens the server found in its prefix cache. Needs the server metrics "Prefix cache lookups" and "Prefix cache hits".',
      }),
      M("vllm:kv_cache_usage_perc.max", "Max KV cache use", "%", 1, "low", {
        part: "server",
        scale: 100,
        info: EXPLAIN.kv,
      }),
      M("vllm:num_requests_waiting.max", "Most requests waiting", "requests", 0, "low", { part: "server" }),
      M("vllm:num_preemptions.delta", "Preemptions per stage", "count", 0, "low", { part: "server" }),
    ],
  },
];

/** Summary charts: throughput and the three waits a user feels (typical request). */
const SUMMARY_METRICS: Metric[] = ["throughput", "ttft", "itl", "latency"].map(
  (id) => SECTIONS.find((section) => section.id === id)!.metrics[0],
);

/** The run's level with the highest output tokens per second. */
function peakLevel(run: CompareRun): Level | undefined {
  return run.by_concurrency.reduce<Level | undefined>(
    (best, level) =>
      (level.metrics.output_tokens_per_s?.mean ?? -1) > (best?.metrics.output_tokens_per_s?.mean ?? -1) ? level : best,
    undefined,
  );
}

/** Error rate over all levels, weighted by requests. */
function overallErrorRate(run: CompareRun): number | null {
  let requests = 0,
    errors = 0;
  for (const level of run.by_concurrency) {
    requests += (level.metrics.requests?.mean ?? 0) * level.repetitions;
    errors += (level.metrics.errors?.mean ?? 0) * level.repetitions;
  }
  return requests ? (errors / requests) * 100 : null;
}

/** Index of the best value in a list (null values ignored). */
function bestIndex(values: (number | null)[], better: "high" | "low"): number {
  let best = -1;
  values.forEach((v, i) => {
    if (v === null) return;
    if (best < 0 || (better === "high" ? v > values[best]! : v < values[best]!)) best = i;
  });
  return values.filter((v) => v !== null).length > 1 ? best : -1;
}

export function Swatch({ index }: { index: number }) {
  return (
    <span
      style={{
        display: "inline-block",
        width: 10,
        height: 10,
        borderRadius: 3,
        marginRight: 8,
        background: SERIES_COLORS[index % 8],
      }}
    />
  );
}

/** Run cell of every table: colour, "#id name" (a link to the run) and its label under it. */
function RunCell({ run, index }: { run: CompareRun; index: number }) {
  return (
    <div className="run-cell">
      <Swatch index={index} />
      <div>
        <Link to={`/runs/${run.id}`}>
          <b>#{run.id}</b> {run.name}
        </Link>
        {run.variant && <div className="muted small">{run.variant}</div>}
      </div>
    </div>
  );
}

// ─── Runs without vLLM server metrics ───────────────────────────────────────

const hasServerMetrics = (run: CompareRun) =>
  run.by_concurrency.some((level) => Object.keys(level.server ?? {}).length > 0);

/** Same wording as the run page: why a run has no server numbers. */
function noServerReason(run: CompareRun): string {
  if (!run.config.vllm?.enabled) return "Switched off for the suite";
  if (run.by_concurrency.length > 0) return "Not available for the endpoint";
  return UNFINISHED.includes(run.status) ? "No results yet" : "No results";
}

/** Which runs have no server metrics and why, so an empty section is never left unexplained. */
function ServerMetricsNote({ runs }: { runs: CompareRun[] }) {
  const missing = runs.filter((run) => !hasServerMetrics(run));
  if (!missing.length) return null;
  const reasons = [...new Set(missing.map(noServerReason))];
  const title =
    missing.length === runs.length && reasons.includes("No results yet")
      ? "No vLLM server metrics to compare yet."
      : missing.length === runs.length
        ? "No vLLM server metrics to compare: none of these runs recorded them."
        : "Some runs have no vLLM server metrics, so they are missing from these charts.";
  return (
    <div className="alert warn stack gap-4">
      <b>{title}</b>
      <ul className="m-0">
        {reasons.map((reason) => (
          <li key={reason}>
            <b>{reason}:</b>{" "}
            {missing
              .filter((run) => noServerReason(run) === reason)
              .map((run) => `#${run.id} ${run.name}`)
              .join(", ")}
          </li>
        ))}
      </ul>
    </div>
  );
}

// ─── Concurrency and KV cache filling mixed ─────────────────────────────────

/** True when some runs are concurrency tests and some KV cache filling tests. */
const mixesTestTypes = (runs: CompareRun[]) =>
  runs.some((run) => isCacheTest(run.config)) && runs.some((run) => !isCacheTest(run.config));

/** One row per test type: its runs by name and a button that compares only those. */
function RunTypesTable({ runs }: { runs: CompareRun[] }) {
  const types = [
    { label: "Concurrency", runs: runs.filter((run) => !isCacheTest(run.config)) },
    { label: "KV cache filling", runs: runs.filter((run) => isCacheTest(run.config)) },
  ];
  return (
    <table className="mixed-types">
      <thead>
        <tr>
          <th>Test type</th>
          <th>Tests</th>
          <th aria-label="Compare" />
        </tr>
      </thead>
      <tbody>
        {types.map((type) => (
          <tr key={type.label}>
            <td className="nowrap">
              <b>{type.label}</b>
            </td>
            <td>
              <div className="stack-tight">
                {type.runs.map((run) => (
                  <div key={run.id} className="run-cell nowrap">
                    <Swatch index={runs.indexOf(run)} />
                    <Link to={`/runs/${run.id}`}>
                      <b>#{run.id}</b> {run.name}
                    </Link>
                  </div>
                ))}
              </div>
            </td>
            <td className="actions-cell">
              {type.runs.length > 1 ? (
                <Button asChild variant="outline">
                  <Link to={`/compare?ids=${type.runs.map((run) => run.id).join(",")}`}>Show comparison of these</Link>
                </Button>
              ) : (
                <HoverTip text="Only one test of this type: nothing to compare it with" className="inline-flex">
                  <Button variant="outline" disabled>
                    Show comparison of these
                  </Button>
                </HoverTip>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Above everything when the test types are mixed (there are no chart sections then). */
function MixedChartsBox({ runs }: { runs: CompareRun[] }) {
  return (
    <div className="mixed-box stack">
      <div className="mixed-box-title">⚠ Concurrency and KV cache filling tests can't be compared together</div>
      <div className="muted">
        Concurrency tests measure at numbers of concurrent requests, KV cache filling tests at counts of unique prompts.
        Please choose 1 type below.
      </div>
      <RunTypesTable runs={runs} />
    </div>
  );
}

/**
 * Chart of one metric over the concurrency levels (one line per run), with the numbers below it.
 * The run page uses it too, with one "run" per repetition: then `label` names each line and
 * `cell` draws the first column of the table.
 */
export function MetricCard({
  metric,
  runs,
  levels,
  label,
  cell,
  firstColumn = "Run",
  cacheTest = false,
}: {
  metric: Metric;
  runs: CompareRun[];
  levels: number[];
  firstColumn?: string;
  /** KV cache filling: the levels are counts of unique prompts, not concurrencies. */
  cacheTest?: boolean;
  label?: (run: CompareRun) => string;
  cell?: (run: CompareRun, index: number) => ReactNode;
}) {
  const rows = levels.map((c) => {
    const row: ChartRow = { concurrency: c };
    runs.forEach((run) => {
      const s = stat(
        run.by_concurrency.find((l) => l.concurrency === c),
        metric,
      );
      const k = metric.scale ?? 1;
      if (s)
        Object.assign(row, {
          [`r${run.id}`]: s.mean * k,
          [`r${run.id}_std`]: s.std * k,
          [`r${run.id}_min`]: s.min * k,
          [`r${run.id}_max`]: s.max * k,
          [`r${run.id}_n`]: s.n,
        });
    });
    return row;
  });
  if (!rows.some((row) => runs.some((run) => row[`r${run.id}`] !== undefined))) return null;
  return (
    // Very many levels need the full row, so the number table fits without scrolling sideways (1080p).
    <div className={"stack gap-0" + (levels.length >= FULL_ROW_LEVELS ? " span-row" : "")}>
      <LineCard
        title={metric.label}
        info={metric.info}
        unit={metric.unit}
        xKey="concurrency"
        xLabel={cacheTest ? "Unique prompts" : "Concurrency"}
        data={rows}
        decimals={metric.decimals}
        better={metric.better}
        goal={metric.better === "high" ? HIGHER_IS_BETTER : LOWER_IS_BETTER}
        series={runs.map((r) => ({ key: `r${r.id}`, label: label ? label(r) : `#${r.id} ${runTitle(r)}` }))}
      />
      <div className="table-wrap mt-n6">
        <table>
          <thead>
            <tr>
              <th>{firstColumn}</th>
              {levels.map((c) => (
                <th key={c} className="num">
                  {cacheTest ? `${fmt(c, 0)} unique` : `c=${c}`}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {runs.map((run, i) => (
              <tr key={run.id}>
                <td>{cell ? cell(run, i) : <RunCell run={run} index={i} />}</td>
                {rows.map((row) => {
                  const values = runs.map((r) => row[`r${r.id}`] ?? null);
                  const best = bestIndex(values, metric.better) === i;
                  // Against the average of the runs at this level, on its own line at the top right.
                  const delta = vsAverage(values)[i];
                  return (
                    <td key={row.concurrency} className={"num" + (best ? " best" : "")}>
                      {delta !== null && (
                        <div className="delta-line">
                          <Delta percent={delta} better={metric.better} />
                        </div>
                      )}
                      {fmt(row[`r${run.id}`], metric.decimals)}
                      {(row[`r${run.id}_n`] ?? 0) > 1 && (
                        <div className="pm">± {fmt(row[`r${run.id}_std`], metric.decimals)}</div>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** On top of the summary while a run goes on: what is still to come, so the numbers are not taken as final. */
function StillRunningNote({ runs }: { runs: CompareRun[] }) {
  const unfinished = runs.filter((run) => UNFINISHED.includes(run.status));
  if (!unfinished.length) return null;
  const overall = statusOfSet(runs);
  const started = overall === "running" || runs.some((run) => run.by_concurrency.length > 0);
  const title =
    overall === "paused" ? "Paused, waiting for Continue." : started ? "Still running." : "Not started yet.";
  const states = UNFINISHED.map((status) => ({
    status,
    count: unfinished.filter((run) => run.status === status).length,
  })).filter(({ count }) => count > 0);
  return (
    <div className="alert info" role="status">
      <b>{title}</b> {runs.length - unfinished.length} of {runs.length} runs ended,{" "}
      {states.map(({ status, count }) => `${count} ${statusLabel(status)}`).join(", ")}. The numbers below are not
      final; this page updates every 3 seconds.
    </div>
  );
}

export function ComparePage() {
  const [params] = useSearchParams();
  const ids = params.get("ids") ?? "";
  // Read again every 3 s while a run goes on, and once more when the last one ended.
  const [pollMs, setPollMs] = useState(0);
  const { data, error } = useLoad(() => api<CompareRun[]>(`/compare?ids=${ids}`), [ids], pollMs);
  const runs = data ?? [];
  const goingOn = runs.some((run) => UNFINISHED.includes(run.status));
  useEffect(() => setPollMs(goingOn ? 3000 : 0), [goingOn]);
  useAiPage(`Compare runs ${runs.map((r) => `#${r.id} "${runTitle(r)}"`).join(", ") || ids}`);
  const levels = [...new Set(runs.flatMap((r) => r.by_concurrency.map((l) => l.concurrency)))].sort((a, b) => a - b);
  const mixed = mixesTestTypes(runs);
  // With concurrency and KV cache filling mixed: no chart sections; the box to choose a type comes first.
  const sections = [
    ...(mixed ? [{ id: "mixed", title: "Choose a type" }] : []),
    { id: "setup", title: "What was tested" },
    { id: "summary", title: "Summary" },
    ...(mixed ? [] : SECTIONS),
  ];

  // Highlight the section that is on screen in the side menu.
  const [active, setActive] = useState("setup");
  // The active one is the last section whose heading has scrolled past the top area.
  useEffect(() => {
    const update = () => {
      let current = "setup";
      document.querySelectorAll<HTMLElement>(".compare-section").forEach((el) => {
        if (el.getBoundingClientRect().top <= 120) current = el.id;
      });
      setActive(current);
    };
    // Scroll events do not bubble, so listen in the capture phase to catch any scrolling container.
    document.addEventListener("scroll", update, true);
    update();
    return () => document.removeEventListener("scroll", update, true);
  }, [data]);
  const jump = (id: string) => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });

  // Summary: each run at its peak-throughput level.
  const peaks = runs.map(peakLevel);
  const summaryColumns: {
    label: string;
    info: string;
    get: (run: CompareRun, i: number) => number | null;
    decimals: number;
    better: "high" | "low";
  }[] = [
    {
      label: "Peak output tok/s",
      info: EXPLAIN.throughput + " The highest value over all concurrency levels.",
      get: (_, i) => value(peaks[i], SECTIONS[0].metrics[0]),
      decimals: 1,
      better: "high",
    },
    {
      label: "Requests/s",
      info: EXPLAIN.rps,
      get: (_, i) => value(peaks[i], SECTIONS[0].metrics[2]),
      decimals: 2,
      better: "high",
    },
    {
      label: "TTFT p50 (ms)",
      info: EXPLAIN.ttft,
      get: (_, i) => value(peaks[i], SECTIONS[1].metrics[0]),
      decimals: 1,
      better: "low",
    },
    {
      label: "TTFT p99 (ms)",
      info: EXPLAIN.percentiles,
      get: (_, i) => value(peaks[i], SECTIONS[1].metrics[2]),
      decimals: 1,
      better: "low",
    },
    {
      label: "Between tokens p50 (ms)",
      info: EXPLAIN.itl,
      get: (_, i) => value(peaks[i], SECTIONS[2].metrics[0]),
      decimals: 2,
      better: "low",
    },
    {
      label: "Between tokens p99 (ms)",
      info: EXPLAIN.itl,
      get: (_, i) => value(peaks[i], SECTIONS[2].metrics[2]),
      decimals: 2,
      better: "low",
    },
    {
      label: "Latency p99 (ms)",
      info: EXPLAIN.latency,
      get: (_, i) => value(peaks[i], SECTIONS[3].metrics[2]),
      decimals: 0,
      better: "low",
    },
    {
      label: "Errors (all levels)",
      info: EXPLAIN.errors,
      get: (run) => overallErrorRate(run),
      decimals: 2,
      better: "low",
    },
  ];
  const summaryValues = summaryColumns.map((column) => runs.map((run, i) => column.get(run, i)));

  // Warn when the runs differ in ways that make the numbers hard to compare. A different model is not
  // warned about: comparing models is what Compare is for.
  const differs = (pick: (r: CompareRun) => string) => new Set(runs.map(pick)).size > 1;
  const warnings = [
    differentSettings(runs).length > 0 &&
      `The runs used different suite settings: ${differentSettings(runs).join(", ")}.`,
    differs((r) => r.engine) &&
      "The runs used different engines. Tools measure some values differently (for example time between tokens), so compare with care.",
    differs((r) => JSON.stringify(r.config.extra_body ?? {})) &&
      "The runs sent different extra request fields (kwargs, for example thinking off and on), which is often the point of the comparison.",
    differs((r) => r.prompts_key) &&
      "The runs sent different prompts, so their token counts and times differ for that reason too.",
    differs((r) => String(r.config.max_tokens)) && "The runs allowed different answer lengths (max output tokens).",
    differs((r) => String(!!r.config.random_order)) &&
      "Some runs sent the prompts in random order and some in list order.",
    differs((r) => String(!!r.config.unique_prompts)) &&
      "Some runs avoided prefix-cache hits (unique tag per request) and some allowed the cache. Cached prompts make time to first token and throughput look better, so compare with care.",
  ].filter(Boolean) as string[];

  return (
    <div className="stack compare-page">
      <div className="page-head mb-0">
        <div>
          <div className="small">
            <Link to="/runs">← Runs</Link>
          </div>
          <h1>Compare runs</h1>
          <div className="muted">
            Every number of the selected runs side by side. Values are averages of the repetitions; “±” is the variation
            between them. The best value of each column is <span className="best-sample">highlighted</span>.
          </div>
        </div>
        {runs.length > 0 && (
          <div className="row">
            <Button asChild variant="outline">
              <a
                href={`/api/compare/export?ids=${ids}&format=csv`}
                title="One row per run and level (KV cache filling: cold and warm apart): the average and variation of every request and vLLM server metric"
              >
                Download CSV
              </a>
            </Button>
            <Button asChild>
              <a
                href={`/api/compare/export?ids=${ids}&format=pdf`}
                title="What was tested, the summary and the main charts, to share or print"
              >
                PDF report
              </a>
            </Button>
          </div>
        )}
      </div>
      <ErrorBox error={error} />
      {data && runs.length === 0 && (
        <div className="card empty">No runs selected. Tick runs on the Runs page and press Compare.</div>
      )}
      {runs.length > 0 && (
        <div className="compare-layout">
          <div className="stack">
            {mixed && (
              <section id="mixed" className="compare-section">
                <MixedChartsBox runs={runs} />
              </section>
            )}
            <section id="setup" className="compare-section stack">
              <h2 className="m-0">What was tested</h2>
              <div className="card flush">
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Run</th>
                        <th>Endpoint / model</th>
                        <th>Suite</th>
                        <th>Engine</th>
                        <th>Load type</th>
                        <th>Load</th>
                        <th className="num">Prompts</th>
                        <th className="num">Max tokens</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {runs.map((run, i) => (
                        <tr key={run.id}>
                          <td>
                            <RunCell run={run} index={i} />
                          </td>
                          <td className="wrap">
                            {run.endpoint_name}
                            <div className="muted small mono">{run.model}</div>
                          </td>
                          <td className="wrap">{run.suite_name}</td>
                          <td>{run.engine}</td>
                          <td>{isCacheTest(run.config) ? "KV cache filling" : "Concurrency"}</td>
                          <td className="wrap">
                            {describeLoad(run.config)}
                            <div className="muted small">{levelsText(run.config)}</div>
                          </td>
                          <td className="num">
                            {promptCount(run.config)}
                            <div className="muted small" title={cacheNote(run.config).title}>
                              {cacheNote(run.config).text}
                            </div>
                          </td>
                          <td className="num">{run.config.max_tokens}</td>
                          <td className={"status-text " + (STATUS_COLOUR[run.status] ?? "none")}>
                            {statusLabel(run.status)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
              {/* Mixed test types: the large warning on top says enough. */}
              {warnings.length > 0 && !mixed && (
                <div className="alert warn-box">
                  <b>⚠ Not a like-for-like comparison:</b>
                  <ul style={{ margin: "4px 0 0", paddingLeft: 20 }}>
                    {warnings.map((w) => (
                      <li key={w}>{w}</li>
                    ))}
                  </ul>
                </div>
              )}
            </section>

            <section id="summary" className="compare-section stack">
              <StillRunningNote runs={runs} />
              <h2 className="m-0">Summary</h2>
              <div className="muted small">
                Each run at its <b>peak level</b>: the concurrency where it reached its highest output tokens per
                second. {!mixed && "The charts show every level."}
                <Info
                  text={
                    "The main numbers: throughput, time to first token, time between tokens, request latency.\np50: the typical request.\np99: the slowest ones users notice."
                  }
                />
              </div>
              <div className="card flush">
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Run</th>
                        <th className="num">
                          Peak at
                          <Info
                            text={
                              "The concurrency level where this run reached its highest output tokens per second (c = concurrent requests).\nThe other summary columns are measured at this level."
                            }
                          />
                        </th>
                        {summaryColumns.map((c) => (
                          <th key={c.label} className="num">
                            {c.label}
                            <Info text={c.info} />
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {runs.map((run, i) => (
                        <tr key={run.id}>
                          <td>
                            <RunCell run={run} index={i} />
                          </td>
                          <td className="num">
                            {peaks[i]
                              ? isCacheTest(run.config)
                                ? `${fmt(peaks[i]!.concurrency, 0)} unique`
                                : `c=${peaks[i]!.concurrency}`
                              : "–"}
                          </td>
                          {summaryColumns.map((c, ci) => (
                            <td
                              key={c.label}
                              className={"num" + (bestIndex(summaryValues[ci], c.better) === i ? " best" : "")}
                            >
                              {fmt(summaryValues[ci][i], c.decimals)}
                              {c.label.startsWith("Errors") && summaryValues[ci][i] !== null ? "%" : ""}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
              {!mixed && (
                <div className={"grid-2 summary-charts" + (levels.length >= WIDE_CARD_LEVELS ? " compare-wide" : "")}>
                  {SUMMARY_METRICS.map((metric) => (
                    <MetricCard
                      key={metric.key}
                      metric={metric}
                      runs={runs}
                      levels={levels}
                      cacheTest={runs.every((r) => isCacheTest(r.config))}
                    />
                  ))}
                </div>
              )}
            </section>

            {!mixed &&
              SECTIONS.map((section) => (
                <section key={section.id} id={section.id} className="compare-section stack">
                  <h2 className="m-0">
                    {section.title}
                    <Info text={section.info} />
                  </h2>
                  {section.id === "server" && <ServerMetricsNote runs={runs} />}
                  <div className={"grid-2" + (levels.length >= WIDE_CARD_LEVELS ? " compare-wide" : "")}>
                    {section.metrics.map((metric) => (
                      <MetricCard
                        key={metric.key}
                        metric={metric}
                        runs={runs}
                        levels={levels}
                        cacheTest={runs.length > 0 && runs.every((r) => isCacheTest(r.config))}
                      />
                    ))}
                  </div>
                </section>
              ))}
          </div>

          <nav className="card section-nav" aria-label="Sections">
            <div className="muted small" style={{ padding: "0 8px 4px" }}>
              Jump to
            </div>
            {sections.map((s) => (
              <a
                key={s.id}
                href={`#${s.id}`}
                className={active === s.id ? "active" : ""}
                onClick={(e) => {
                  e.preventDefault();
                  jump(s.id);
                }}
              >
                {s.title}
              </a>
            ))}
          </nav>
        </div>
      )}
    </div>
  );
}
