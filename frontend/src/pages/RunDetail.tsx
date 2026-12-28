import { Fragment, ReactNode, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, can, downloadFile } from "../api";
import { NAME_MAX, TEXT_MAX } from "../constants";
import {
  cacheNote,
  isCacheTest,
  levelsOf,
  loadTypeLabel,
  fmt,
  fmtDate,
  fmtDuration,
  mean,
  fmtDurationWords,
  pauseWaitNote,
  promptCount,
  statusOfSet,
  StatusColour,
  STATUS_COLOUR,
  UNFINISHED,
  statusLabel,
  runTitle,
  serverMean,
  systemPromptText,
} from "../format";
import { EXPLAIN } from "../texts";
import { Level, ServerMetricsOptions, SetMember, Run, Stage, SuiteConfig, User } from "../types";
import {
  ChartRow,
  Column,
  CommandText,
  CopyButton,
  DataTable,
  ErrorBox,
  Info,
  HIGHER_IS_BETTER,
  LineCard,
  LOWER_IS_BETTER,
  PromptFileBlock,
  StatusBadge,
  Tabs,
  useDialog,
  useHashTab,
  useLoad,
} from "../components";
import { CompareRun, MetricCard, SECTIONS, Swatch } from "./Compare";
import { describePerLevel } from "./Suites";
import { TaskIcon } from "../components/TaskList";
import { RunTasks } from "./RunTasks";
import { useAiPage } from "../ai";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ChevronDown } from "lucide-react";

// ─── Chart rows from the results ────────────────────────────────────────────

/** A point of the server timeline. Older runs used short keys (running, waiting, kv_cache, gen_tokens_per_s). */
type Sample = Record<string, number>;
const timelineValue = (s: Sample, name: string, oldKey: string) => s[name] ?? s[oldKey];

// vLLM values turned into friendly chart keys: [chart key, vLLM flat key, multiplier].
const SERVER_KEYS: [string, string, number][] = [
  ["ttft_ms", "vllm:time_to_first_token_seconds.mean", 1000],
  ["itl_ms", "vllm:inter_token_latency_seconds.mean", 1000],
  ["queue_ms", "vllm:request_queue_time_seconds.mean", 1000],
  ["prefill_ms", "vllm:request_prefill_time_seconds.mean", 1000],
  ["decode_ms", "vllm:request_decode_time_seconds.mean", 1000],
  ["e2e_ms", "vllm:e2e_request_latency_seconds.mean", 1000],
  ["gen_tps", "vllm:generation_tokens.per_s", 1],
  ["prompt_tps", "vllm:prompt_tokens.per_s", 1],
  ["running_avg", "vllm:num_requests_running.avg", 1],
  ["waiting_avg", "vllm:num_requests_waiting.avg", 1],
  ["kv_max", "vllm:kv_cache_usage_perc.max", 100],
  ["cache_hit_pct", "vllm:prefix_cache_hit_rate.avg", 100], // share of prompt tokens found in the prefix cache
];
// Of the two lines of "Requests on the server", only the waiting one has a better direction.
const WAITING_GOAL = "Lower is better for Waiting.";

const CACHE_HIT_INFO =
  'Share of the prompt tokens the server found in its prefix cache during each level, so it did not have to read them again.\nNeeds: the server metrics "Prefix cache lookups" and "Prefix cache hits".\nWith Avoid prefix-cache hits on: it should stay low (a shared system prompt may still be cached).';
const WARM_HIT_INFO =
  "Share of the prompt tokens found in the prefix cache during the warm repetitions (2 and later), averaged. Close to 100% means the cache held this count.";
const TOTAL_TOKENS_INFO =
  "Prompt and output tokens per second, added up over all requests running together. Higher is better.";

type StatValue = { mean: number; std: number; min: number; max: number; n: number };

/** Add mean, std, min, max and n of a stat to a chart row under `key`. */
function putStat(row: ChartRow, key: string, stat: StatValue, scale = 1) {
  row[key] = stat.mean * scale;
  row[key + "_std"] = stat.std * scale;
  row[key + "_min"] = stat.min * scale;
  row[key + "_max"] = stat.max * scale;
  row[key + "_n"] = stat.n;
}

/** One chart row per concurrency level from the request results (measured by the engine). */
function chartRows(levels: Level[]): ChartRow[] {
  return levels.map((level) => {
    const row: ChartRow = { concurrency: level.concurrency };
    for (const [key, stat] of Object.entries(level.metrics)) putStat(row, key, stat);
    return row;
  });
}

/** One chart row per concurrency level from the vLLM server values only. */
function serverRows(levels: Level[]): ChartRow[] {
  return levels.map((level) => {
    const row: ChartRow = { concurrency: level.concurrency };
    for (const [key, source, scale] of SERVER_KEYS)
      if (level.server?.[source]) putStat(row, key, level.server[source], scale);
    return row;
  });
}

// ─── Other results tabs: every repetition, cold vs warm ─────────────────────

/**
 * "All repetitions" tab: every metric as a chart with one line per repetition (like comparing
 * runs), each built from that repetition's own stages, with the table below each chart.
 */
function RepetitionsView({ run, stages }: { run: Run; stages: Stage[] }) {
  // 1. One "run" per repetition, its levels made from its own stages (one value each, no spread).
  const one = (v: number) => ({ mean: v, std: 0, min: v, max: v, n: 1 });
  const repetitions = [...new Set(stages.map((s) => s.repetition))].sort((a, b) => a - b);
  const lines: CompareRun[] = repetitions.map((rep) => ({
    id: rep,
    name: `Repetition ${rep}`,
    variant: "",
    model: run.model,
    endpoint_name: run.endpoint_name,
    suite_name: run.suite_name,
    status: run.status,
    engine: run.engine_label,
    created_at: run.created_at,
    config: run.config!,
    prompts_key: "",
    by_concurrency: stages
      .filter((s) => s.repetition === rep)
      .sort((a, b) => a.concurrency - b.concurrency)
      .map((s) => ({
        concurrency: s.concurrency,
        repetitions: 1,
        metrics: Object.fromEntries(
          Object.entries(s.metrics)
            .filter(([, v]) => typeof v === "number")
            .map(([k, v]) => [k, one(v)]),
        ),
        server: Object.fromEntries(Object.entries(s.server ?? {}).map(([k, v]) => [k, one(v)])),
      })),
  }));
  const levels = [...new Set(stages.map((s) => s.concurrency))].sort((a, b) => a - b);
  // 2. The same sections as on Compare; the table's first column names the repetition.
  return (
    <div className="stack">
      <div className="muted small">
        Each repetition on its own: one line per repetition. The percentages compare each repetition with the average of
        all repetitions at that level (green = better).
      </div>
      {SECTIONS.map((section) => (
        <section key={section.id} className="stack">
          <h2 className="m-0">
            {section.title}
            <Info text={section.info} />
          </h2>
          <div className="grid-2">
            {section.metrics.map((metric) => (
              <MetricCard
                key={metric.key}
                metric={metric}
                runs={lines}
                levels={levels}
                cacheTest={isCacheTest(run.config)}
                label={(r) => r.name}
                firstColumn="Repetition"
                cell={(r, i) => (
                  <span className="run-cell">
                    <Swatch index={i} />
                    {r.name}
                  </span>
                )}
              />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

/** Results tabs: "Cold vs warm" (KV cache filling only), the average, every repetition. */
type View = "cold-warm" | "average" | "repetitions";
const VIEWS = ["cold-warm", "average", "repetitions"] as const;
/** Warm hit rate from which a count counts as "held" by the cache. */
const HELD_SHARE = 0.5;
const HELD_INFO =
  'The largest count of unique prompts whose warm repetitions still found at least half of their prompt tokens in the server\'s prefix cache.\nLost at: the first count where they found less, because the cache could no longer hold that many prompts.\nNeeds: the server metrics "Prefix cache lookups" and "Prefix cache hits".';
const UNIQUE_INFO = "KV cache filling: how many different tagged prompts the step sent, each once per repetition.";
const COLD_WARM_INFO =
  "Cold: repetition 1. The tagged prompts were new, so the server had to read all of them.\nWarm: repetitions 2 and later, the same tagged prompts again. While the server's prefix cache still holds them, the first token comes much sooner.\nWhen warm gets as slow as cold, the cache could no longer hold that many prompts.";

/**
 * "Cold vs warm" tab of a KV cache filling run: per count of unique prompts, repetition 1 (cold)
 * against repetitions 2 and later (warm), as two lines on the same charts as Compare.
 */
function ColdWarmView({ run, levels, stages }: { run: Run; levels: Level[]; stages: Stage[] }) {
  // 1. Two "runs" for the charts: cold and warm, their levels made from the run's split summary.
  const part = (id: number, name: string, pick: (l: Level) => Level["cold"]) =>
    ({
      id,
      name,
      variant: "",
      model: run.model,
      endpoint_name: run.endpoint_name,
      suite_name: run.suite_name,
      status: run.status,
      engine: run.engine_label,
      created_at: run.created_at,
      config: run.config!,
      prompts_key: "",
      by_concurrency: levels
        .filter((l) => pick(l)?.repetitions)
        .map((l) => ({ concurrency: l.concurrency, ...pick(l)! })),
    }) as CompareRun;
  const lines = [part(1, "Cold", (l) => l.cold), part(2, "Warm", (l) => l.warm)]; // short: the tables sit under narrow charts
  const counts = levels.map((l) => l.concurrency);
  // 2. The table: size of each count, and cold against warm.
  const kvTokens = run.summary?.kv_cache?.tokens ?? null;
  const caching = run.summary?.kv_cache?.prefix_caching;
  const statOf = (p: Level["cold"], key: string, server = false) =>
    (server ? p?.server : p?.metrics)?.[key]?.mean ?? null;
  const rows = levels.map((l) => {
    const cold = statOf(l.cold, "ttft_ms_p50"),
      warm = statOf(l.warm, "ttft_ms_p50");
    const tokens = statOf(l.cold, "prompt_tokens");
    return {
      count: l.concurrency,
      tokens,
      share: tokens !== null && kvTokens ? (tokens / kvTokens) * 100 : null,
      cold,
      warm,
      change: cold && warm !== null ? ((warm - cold) / cold) * 100 : null,
      hitCold: statOf(l.cold, "vllm:prefix_cache_hit_rate.avg", true),
      hitWarm: statOf(l.warm, "vllm:prefix_cache_hit_rate.avg", true),
    };
  });
  const hasHits = rows.some((r) => r.hitWarm !== null);
  // "Cache held up to": the largest count whose warm repetitions still found at least half of
  // their prompt tokens in the cache, and the first count where they did not.
  const held = rows.filter((r) => r.hitWarm !== null && r.hitWarm >= HELD_SHARE);
  const lost = rows.find((r) => r.hitWarm !== null && r.hitWarm < HELD_SHARE);
  const first = rows[0],
    last = rows[rows.length - 1];
  const totalRequests = stages.reduce((sum, s) => sum + s.metrics.requests, 0);
  const pct = (v: number | null) => (v === null ? "–" : `${v > 0 ? "+" : ""}${fmt(v, 0)}%`);
  return (
    <div className="stack">
      <div className="tiles">
        <Tile
          info={
            "The size of the server's KV cache in tokens (blocks × block size), read from its /metrics page when the run started.\nPrompts that do not fit push older ones out of the prefix cache."
          }
          label="Server KV cache"
          value={kvTokens ? fmt(kvTokens, 0) : "–"}
          unit={kvTokens ? "tokens" : undefined}
          sub={
            kvTokens
              ? caching === false
                ? "prefix caching is OFF on the server"
                : caching
                  ? "prefix caching on"
                  : ""
              : "the server did not report it"
          }
        />
        {hasHits && (
          <Tile
            info={HELD_INFO}
            label={`Cache held up to (≥ ${HELD_SHARE * 100}% warm hits)`}
            value={held.length ? fmt(held[held.length - 1].count, 0) : "–"}
            unit={held.length ? "unique prompts" : undefined}
            sub={
              lost
                ? `lost at ${fmt(lost.count, 0)} (warm hits ${fmt((lost.hitWarm ?? 0) * 100, 0)}%)`
                : "every count stayed cached"
            }
          />
        )}
        <Tile
          info={COLD_WARM_INFO}
          label={`First token, warm vs cold`}
          value={pct(first?.change ?? null)}
          sub={first ? `at ${fmt(first.count, 0)} unique prompts (smallest)` : ""}
        />
        <Tile
          info={COLD_WARM_INFO}
          label="First token, warm vs cold"
          value={pct(last?.change ?? null)}
          sub={last ? `at ${fmt(last.count, 0)} unique prompts (largest)` : ""}
        />
        <Tile
          info={EXPLAIN.errors}
          label="Requests sent"
          value={fmt(totalRequests, 0)}
          sub={`concurrency ${run.config?.cache_concurrency ?? 1}`}
        />
      </div>
      {caching === false && (
        <div className="alert">
          The server reported that prefix caching is off, so warm repetitions cannot be faster. Start vLLM with prefix
          caching on to use this test.
        </div>
      )}
      <div className="muted small">
        <b>Cold</b> is repetition 1, <b>warm</b> the repetitions after it with the same tagged prompts. While the
        server's cache holds a count, warm is much faster than cold; where warm becomes as slow as cold, the cache is
        full.
        <Info text={COLD_WARM_INFO} />
        {!hasHits && ` ${noHitRateHint(run)}`}
      </div>
      <Group
        title="Cache filling"
        sub="Per count of unique prompts: size, first token cold and warm"
        info={COLD_WARM_INFO}
        open
      >
        <div className="table-wrap">
          <table className="live">
            <thead>
              <tr>
                <th className="num">
                  Unique prompts
                  <Info text={UNIQUE_INFO} />
                </th>
                <th className="num">
                  Prompt tokens
                  <Info text="Prompt tokens of one repetition of this count, as counted by the engine. Roughly what the count puts in the cache." />
                </th>
                <th className="num">
                  KV cache share
                  <Info text="Prompt tokens of the count divided by the server's KV cache size. Over 100% cannot all stay cached." />
                </th>
                <th className="num">
                  Cold TTFT (ms)
                  <Info text={"Time to first token of the cold repetition, p50 (typical request).\n" + EXPLAIN.ttft} />
                </th>
                <th className="num">
                  Warm TTFT (ms)
                  <Info text="Time to first token of the warm repetitions, p50 (typical request), averaged." />
                </th>
                <th className="num">
                  Warm vs cold
                  <Info text="How much faster (−) the warm repetitions got their first token than the cold one." />
                </th>
                {hasHits && (
                  <th className="num">
                    Cold hits
                    <Info text={CACHE_HIT_INFO} />
                  </th>
                )}
                {hasHits && (
                  <th className="num">
                    Warm hits
                    <Info text={WARM_HIT_INFO} />
                  </th>
                )}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.count}>
                  <td className="num">
                    <b>{fmt(r.count, 0)}</b>
                  </td>
                  <td className="num">{fmt(r.tokens, 0)}</td>
                  <td className="num">{r.share === null ? "–" : `${fmt(r.share, 0)}%`}</td>
                  <td className="num">{fmt(r.cold)}</td>
                  <td className="num">{fmt(r.warm)}</td>
                  <td className="num">
                    <b>{pct(r.change)}</b>
                  </td>
                  {hasHits && <td className="num">{r.hitCold === null ? "–" : `${fmt(r.hitCold * 100, 1)}%`}</td>}
                  {hasHits && <td className="num">{r.hitWarm === null ? "–" : `${fmt(r.hitWarm * 100, 1)}%`}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Group>
      {SECTIONS.map((section) => (
        <section key={section.id} className="stack">
          <h2 className="m-0">
            {section.title}
            <Info text={section.info} />
          </h2>
          <div className="grid-2">
            {section.metrics.map((metric) => (
              <MetricCard
                key={metric.key}
                metric={metric}
                runs={lines}
                levels={counts}
                cacheTest
                label={(r) => r.name}
                firstColumn="Repetition"
                cell={(r, i) => (
                  <span className="run-cell">
                    <Swatch index={i} />
                    {r.name}
                  </span>
                )}
              />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

// ─── Small building blocks of the page ──────────────────────────────────────

/** Compact pane at the top of the run page: name, suite, load type, tags, server metrics, levels, repetitions. */
function RunFacts({ run, serverSetup }: { run: Run; serverSetup: ServerMetricsOptions }) {
  const c = run.config!;
  const set = isSet(run); // of the whole test; its runs share the suite, engine and agent
  const members = set ? run.group! : [run];
  const cacheTest = isCacheTest(c);
  const tags = cacheTest
    ? "On · new tags for each count"
    : !c.unique_prompts
      ? "Off (cache allowed)"
      : c.tags_per_level
        ? "On · new every level and repetition"
        : "On · new every repetition";
  // Two rows: what ran where, then how the load was made.
  const first: [string, string][] = [
    set
      ? ["Name", `${run.name} (${members.map((member) => `#${member.id}`).join(", ")})`]
      : ["Name", `#${run.id} ${run.name}`],
    ["Suite", run.suite_name],
    [
      set ? "Endpoints / models" : "Endpoint / model",
      [...new Set(members.map((member) => `${member.endpoint_name} · ${member.model}`))].join(", "),
    ],
    [
      "Engine",
      `${run.engine_label}${run.summary?.engine_version && run.engine !== "builtin" ? ` ${run.summary.engine_version}` : ""}`,
    ],
    ["Agent", run.agent_name || "— (ran inside the app)"],
  ];
  const second: [string, string][] = [
    ["Load type", loadTypeLabel(c)],
    ["Unique tags", tags],
    [
      "vLLM metrics",
      serverSetup.enabled
        ? `On · ${serverSetup.metrics.length || "all"} metrics · every ${serverSetup.interval_s}s`
        : "Off",
    ],
    cacheTest
      ? ["Prompt counts", `${levelsOf(c).join(", ")} · concurrency ${c.cache_concurrency ?? 1}`]
      : ["Concurrency", c.concurrency_levels.join(", ")],
    ["Repetitions", cacheTest ? `${c.repetitions} (1 cold, ${c.repetitions - 1} warm)` : String(c.repetitions)],
  ];
  return (
    <div className="card run-facts" aria-label="Run details">
      {[first, second].map((row, i) => (
        <dl key={i} className="run-facts-row">
          {row.map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd title={value}>{value}</dd>
            </div>
          ))}
        </dl>
      ))}
    </div>
  );
}

function CodeBlock({ title, text }: { title: string; text: string }) {
  return (
    <div>
      <div className="row small justify-between">
        <b>{title}</b>
        <CopyButton text={text} variant="link" />
      </div>
      <CommandText text={text} />
    </div>
  );
}

/** Why a KV cache filling run shows no prefix-cache hit rate. */
function noHitRateHint(run: Run): string {
  if (!serverSetupOf(run).enabled) {
    return "Turn on vLLM server metrics in the suite to also see the prefix-cache hit rate.";
  }
  return "No prefix-cache hit rate: the server did not report it, or its metric is not selected in the suite.";
}

/** Why a run has no server numbers to download, or "" when it has them (same words as on Compare). */
function serverMissing(run: Run, serverSetup: ServerMetricsOptions): string {
  if (!serverSetup.enabled) return "Switched off for the suite of this run.";
  if (!(run.stages ?? []).some((stage) => stage.vllm?.available)) return "Not available for this endpoint.";
  return "";
}

/** "Download CSV" menu (shadcn/ui DropdownMenu): the CSV files, each explained in one line; a file the
 * run has no data for is greyed out with the reason. */
function DownloadMenu({
  url,
  serverReason,
  timelineReason,
}: {
  url: (query: string) => string;
  serverReason: string;
  timelineReason: string;
}) {
  const files: [string, string, string, string?][] = [
    [
      "format=csv&kind=summary",
      "Summary (CSV)",
      "One row per concurrency level: the average of the repetitions and how much they varied, request results and vLLM server metrics (empty when not read). Start here.",
    ],
    [
      "format=csv&kind=stages",
      "Every stage (CSV)",
      "One row per stage (one repetition at one concurrency level), with its own results.",
    ],
    [
      "format=csv&kind=requests",
      "Every request (CSV)",
      "One row per request sent: time to first token, latency, tokens, errors. The raw data.",
    ],
    [
      "format=csv&kind=server",
      "vLLM server metrics per stage (CSV)",
      "One row per stage with the numbers the vLLM server reported on /metrics.",
      serverReason,
    ],
    [
      "format=csv&kind=timeline",
      "vLLM server metrics, every second (CSV)",
      "One row per reading (about every second): requests running and waiting, KV cache use, tokens per second.",
      serverReason || timelineReason,
    ],
  ];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline">
          Download CSV <ChevronDown />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-80">
        {files.map(([query, title, explain, missing]) =>
          missing ? (
            <DropdownMenuItem key={query} disabled className="flex-col items-start gap-0.5">
              <span className="font-medium">{title}</span>
              <span className="text-xs text-muted-foreground">No data: {missing}</span>
            </DropdownMenuItem>
          ) : (
            <DropdownMenuItem key={query} asChild className="flex-col items-start gap-0.5">
              <a href={url(query)} className="text-foreground no-underline hover:no-underline">
                <span className="font-medium">{title}</span>
                <span className="text-xs text-muted-foreground">{explain}</span>
              </a>
            </DropdownMenuItem>
          ),
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Collapsible group of charts and tables. */
function Group({
  title,
  sub,
  info,
  open,
  children,
}: {
  title: string;
  sub: string;
  info?: string;
  open?: boolean;
  children: ReactNode;
}) {
  return (
    <details className="card group" open={open}>
      <summary>
        {title}
        {info && <Info text={info} />} <span className="muted small">{sub}</span>
      </summary>
      <div className="stack group-body">{children}</div>
    </details>
  );
}

/** "average ± variation between runs" for a table cell. */
function meanWithSpread(level: Level, key: string, decimals = 1) {
  const stat = level.metrics[key];
  if (!stat) return "–";
  return (
    <>
      {fmt(stat.mean, decimals)}
      {stat.n > 1 && (
        <>
          {" "}
          <span className="pm">± {fmt(stat.std, decimals)}</span>
        </>
      )}
    </>
  );
}

/** " · ± 1.2" when a level was run more than once. */
function spreadText(level: Level, key: string): string {
  const stat = level.metrics[key];
  return stat && stat.n > 1 ? ` · ± ${fmt(stat.std)}` : "";
}

export function Tile({
  label,
  value,
  unit,
  sub,
  info,
}: {
  label: string;
  value: string;
  unit?: string;
  sub?: ReactNode;
  info?: string;
}) {
  return (
    <div className="card tile">
      <div className="label">
        {label}
        {info && <Info text={info} />}
      </div>
      <div className="value">
        {value}
        {unit && <span className="unit">{unit}</span>}
      </div>
      <div className="sub">{sub || " "}</div>
    </div>
  );
}

// ─── The run page ────────────────────────────────────────────────────────────

/** Server-metrics settings of a run. Older runs have none: they recorded every metric. */
function serverSetupOf(run: Run): ServerMetricsOptions {
  const config = run.config as SuiteConfig & { scrape_interval_s?: number };
  return config.vllm ?? { enabled: true, interval_s: config.scrape_interval_s ?? 1, metrics: [] };
}

/** How the levels are named: concurrent requests, or counts of unique prompts for KV cache filling. */
function levelWording(cacheTest: boolean) {
  return {
    axis: cacheTest ? "Unique prompts" : "Concurrency",
    head: cacheTest ? "Unique prompts" : "Concurrent requests",
    at: (level: number) => (cacheTest ? `${fmt(level, 0)} unique prompts` : `${level} concurrent`),
  };
}
type LevelWording = ReturnType<typeof levelWording>;

/** Status, start and end of the whole test: of the set when the run is part of one, else of the run. */
function wholeTest(run: Run): { status: string; start: string | null; end: string | null } {
  const group = run.group ?? [];
  if (group.length < 2) return { status: run.status, start: run.started_at, end: run.finished_at };
  const sorted = (times: (string | null | undefined)[]) =>
    times.filter((time): time is string => !!time).sort((a, b) => new Date(a).getTime() - new Date(b).getTime());
  const start = sorted(group.map((member) => member.started_at))[0] ?? null;
  const now = statusOfSet(group);
  // Between two runs the next one is queued: the test itself has started and goes on.
  const status = now === "queued" && start ? "running" : now;
  // A canceled pause can end after the last run did.
  const ends = sorted(group.flatMap((member) => [member.finished_at, member.pause_ended_at]));
  const end = UNFINISHED.includes(status) ? null : (ends[ends.length - 1] ?? start);
  return { status, start, end };
}

/** The notes of the whole test. Its runs share them; tests from before 2026-11-29 may have different ones,
 * shown together so that editing them loses nothing. */
function testNotes(run: Run): string {
  const all = isSet(run) ? run.group!.map((member) => member.notes) : [run.notes];
  return [...new Set(all.filter(Boolean))].join("\n");
}

const isSet = (run: Run) => (run.group?.length ?? 0) > 1;

/** What the buttons at the top of the page do (for the whole test). */
type RunActions = {
  startSaved: () => void;
  editSaved: () => void;
  runAgain: () => void;
  clone: () => void;
  rename: () => void;
  editNotes: () => void;
  continueSet: () => void;
  cancel: () => void;
  remove: () => void;
};

type KnownSamples = { runId?: string; samples: Sample[] };

/** The run and all its server samples so far. Only the samples the page does not have yet are downloaded:
 * a running run's page asks every 2 s. */
async function loadRunAndSamples(id: string, known: KnownSamples): Promise<[Run, Sample[]]> {
  if (known.runId !== id) Object.assign(known, { runId: id, samples: [] });
  const start = known.samples.length;
  const [run, fresh] = await Promise.all([
    api<Run>(`/runs/${id}`),
    api<Sample[]>(`/runs/${id}/samples?start=${start}`),
  ]);
  known.samples = known.samples.slice(0, start).concat(fresh); // the same result if two loads overlap
  return [run, known.samples];
}

export function RunDetailPage({ user }: { user: User }) {
  const { id } = useParams();
  const navigate = useNavigate();
  // The "Pause" tab of a set that is open (the id of the run that waits behind it), or null.
  const [pauseTab, setPauseTab] = useState<number | null>(null);
  useEffect(() => setPauseTab(null), [id]); // another run opened: show its results
  const [pollMs, setPollMs] = useState(2000);
  // Results tab, kept in the address; null = the run's own default.
  const [view, chooseView] = useHashTab<View>(VIEWS, null);
  const known = useRef<KnownSamples>({ samples: [] });
  const { data, error, reload, setError } = useLoad(() => loadRunAndSamples(String(id), known.current), [id], pollMs);
  const dialog = useDialog();
  const run = data?.[0];
  const samples = data?.[1] ?? [];
  const active = run ? UNFINISHED.includes(run.status) : true;
  // This run is over but its set goes on: the header, tabs and pauses are kept up to date, less often.
  const setGoesOn = run?.group?.some((member) => UNFINISHED.includes(member.status)) ?? false;
  useEffect(() => setPollMs(active ? 2000 : setGoesOn ? 10_000 : 0), [active, setGoesOn]);
  useAiPage(run ? `Run #${run.id} "${runTitle(run)}" (${run.status})` : `Run #${id}`);

  if (error && !run) return <ErrorBox error={error} />;
  if (!run || !run.config) return null;

  const saved = run.status === "saved";
  const serverSetup = serverSetupOf(run);
  const showError = (e: Error) => setError(e.message);

  /** POST or PATCH this run, then load it again. */
  async function change(path: string, method: "POST" | "PATCH", body?: object) {
    await api(path, method, body).catch(showError);
    reload();
  }
  async function rename() {
    const name = await dialog.ask({
      title: "Rename test",
      input: { label: "Test name", initial: run!.name, minLength: 1, maxLength: NAME_MAX },
    });
    if (name && name !== run!.name) await change(`/runs/${id}`, "PATCH", { name });
  }
  async function editNotes() {
    const notes = await dialog.ask({
      title: "Notes for this test",
      input: { label: "Notes", initial: testNotes(run!), maxLength: TEXT_MAX },
    });
    if (notes !== null) await change(`/runs/${id}`, "PATCH", { notes });
  }
  async function runAgain() {
    const yes = await dialog.confirm({
      title: "Run this test again?",
      message: isSet(run!)
        ? `All ${run!.group!.length} runs of "${run!.name}" run again with the same settings. Their current results are deleted first. This cannot be undone.`
        : `"${runTitle(run!)}" runs again with the same settings. Its current results are deleted first. This cannot be undone.`,
      confirmLabel: "Delete results and run again",
      danger: true,
    });
    if (yes) await change(`/runs/${id}/run-again`, "POST");
  }
  async function remove() {
    const yes = await dialog.confirm({
      title: "Delete this test?",
      message: isSet(run!)
        ? `All ${run!.group!.length} runs of "${run!.name}" and their results will be deleted. This cannot be undone.`
        : `"${runTitle(run!)}" and all its results will be deleted. This cannot be undone.`,
      confirmLabel: "Delete",
      danger: true,
    });
    if (!yes) return;
    try {
      await api(`/runs/${id}/test`, "DELETE");
      navigate("/runs");
    } catch (e) {
      showError(e as Error);
    }
  }
  const continueRun = (runId: number | string) => change(`/runs/${runId}/continue`, "POST");
  const actions: RunActions = {
    startSaved: () => change(`/runs/${id}/start`, "POST"), // a run saved for later (or its whole set) goes in the queue
    editSaved: () => navigate(`/runs?edit=${run.id}`),
    runAgain,
    clone: () => navigate(`/runs?clone=${run.id}`),
    rename,
    editNotes,
    continueSet: () => continueRun(run.group?.find((member) => member.status === "paused")?.id ?? run.id),
    cancel: () => change(`/runs/${id}/cancel`, "POST"),
    remove,
  };

  return (
    <div className="stack">
      <RunHeader run={run} user={user} serverSetup={serverSetup} sampleCount={samples.length} actions={actions} />
      {(run.group?.length ?? 0) > 1 && (
        <div>
          <SetTabs run={run} pauseTab={pauseTab} setPauseTab={setPauseTab} />
          <TabTimes run={run} pauseTab={pauseTab} />
        </div>
      )}
      {dialog.node}
      <ErrorBox error={error} />
      {/* The Pause tab is open: its panel instead of this run's results. */}
      {pauseTab !== null && run.group ? (
        <PausePanel group={run.group} waiterId={pauseTab} canContinue={can(user, "tester")} onContinue={continueRun} />
      ) : (
        <>
          {/* Saved for later: say so; the page below stays visible but greyed out (nothing measured yet). */}
          {saved && (
            <div className="alert info">
              <b>This run was saved for later and has not started yet.</b>
              {can(user, "tester") ? " Press Run now to start it." : ""}
            </div>
          )}
          <div className={saved ? "never-started stack" : "stack"}>
            {run.error && (
              <div className="alert" role="alert">
                <b>Run {run.status}:</b> {run.error}
              </div>
            )}
            {/* Old details removed by Settings -> Storage: shown whether or not the run has results. */}
            {run.summary?.details_deleted_at && (
              <div className="alert info">
                Per-request details and over-time readings of this run were removed on{" "}
                {fmtDate(run.summary.details_deleted_at)} (Settings → Storage). Summaries, charts and the PDF are
                complete; the requests CSV is empty.
              </div>
            )}
            {active && <LiveProgress run={run} />}
            <RunTasks run={run} />
            <RunResults
              run={run}
              samples={samples}
              active={active}
              view={view}
              chooseView={chooseView}
              serverSetup={serverSetup}
            />
            <TopErrors run={run} />
            {run.summary?.reproduce && <ReproduceSection run={run} />}
            <SuiteSettingsUsed run={run} serverSetup={serverSetup} />
          </div>
        </>
      )}
    </div>
  );
}

// ─── Top of the page: title, buttons, details pane, set tabs, progress ───────

/** The title with the buttons at the top right on the same line, then the details pane. */
function RunHeader({
  run,
  user,
  serverSetup,
  sampleCount,
  actions,
}: {
  run: Run;
  user: User;
  serverSetup: ServerMetricsOptions;
  sampleCount: number;
  actions: RunActions;
}) {
  // Everything here is about the whole test: of a set, all its runs; else the run itself.
  const test = wholeTest(run);
  const set = isSet(run);
  const saved = test.status === "saved";
  const goingOn = UNFINISHED.includes(test.status);
  const notes = testNotes(run);
  const paused = set ? run.group!.find((member) => member.status === "paused") : run;
  const tester = can(user, "tester");
  // A run saved for later is edited by the tester who made it, or by an admin.
  const mayEditSaved = saved && (can(user, "admin") || (tester && run.created_by === user.username));
  const exportUrl = (query: string) => `/api/runs/${run.id}/export?${query}${set ? "&whole_test=true" : ""}`;
  // A file of a set has data when any of its runs has.
  const noServer = !set
    ? serverMissing(run, serverSetup)
    : !serverSetup.enabled
      ? "Switched off for the suite of this test."
      : run.group!.some((member) => member.has_server_metrics)
        ? ""
        : "Not available for these endpoints.";
  const hasReadings = set ? run.group!.some((member) => member.has_readings) : sampleCount > 0;
  return (
    <div className="stack-tight run-head">
      <div className="page-head mb-0 items-center">
        <div>
          <div className="small">
            <Link to="/runs">← Runs</Link>
          </div>
          <div className="row">
            <h1>{run.name}</h1>
            {!set && run.variant && (
              <span className="badge" title="Label of this run">
                {run.variant}
              </span>
            )}
            <StatusBadge status={test.status} />
          </div>
          <div className="muted small">
            Started {fmtDate(test.start)} by {run.created_by} · {goingOn ? "running for" : "took"}{" "}
            {fmtDuration(test.start, test.end)}
            {notes && <> · Notes: {notes}</>}
          </div>
        </div>
        <div className="row">
          {tester && saved && <Button onClick={actions.startSaved}>Run now</Button>}
          {mayEditSaved && (
            <Button variant="outline" onClick={actions.editSaved}>
              Edit
            </Button>
          )}
          {tester && !goingOn && !saved && (
            <Button
              variant="outline"
              onClick={actions.runAgain}
              title="Runs this test again with the same settings, prompts, endpoints, models, pauses and tasks. Its current results are deleted first (you are asked before). To keep them, use Clone."
            >
              Run again
            </Button>
          )}
          {tester && (
            <Button
              variant="outline"
              onClick={actions.clone}
              title="Opens the New run window with the settings of this test, to change before starting."
            >
              Clone
            </Button>
          )}
          {tester && (
            <Button variant="outline" onClick={actions.rename}>
              Rename
            </Button>
          )}
          {tester && (
            <Button variant="outline" onClick={actions.editNotes}>
              Notes
            </Button>
          )}
          {tester && paused?.status === "paused" && (
            <Button
              onClick={actions.continueSet}
              title={paused.paused_until ? `Waits for Continue until ${fmtDate(paused.paused_until)}` : undefined}
            >
              Continue
            </Button>
          )}
          {tester && goingOn && (
            <Button
              variant="danger"
              onClick={actions.cancel}
              title={set ? "Cancels every run of this test that has not finished. Finished runs are kept." : undefined}
            >
              {set ? "Cancel test" : "Cancel run"}
            </Button>
          )}
          {!saved && (
            <DownloadMenu
              url={exportUrl}
              serverReason={noServer}
              timelineReason={hasReadings ? "" : "No readings over time were kept."}
            />
          )}
          {!saved && (
            <Button asChild>
              <a
                href={exportUrl("format=pdf")}
                title="Report with all results, charts and the command, to share or print"
              >
                PDF report
              </a>
            </Button>
          )}
          {can(user, "admin") && !goingOn && (
            <Button variant="danger" onClick={actions.remove}>
              Delete
            </Button>
          )}
        </div>
      </div>
      <RunFacts run={run} serverSetup={serverSetup} />
    </div>
  );
}

/** The dot of the pause before this run (the same rules as its text, pauseStatus). */
function pauseDot(waiter: SetMember): StatusColour {
  if (waiter.status === "paused") return "waiting";
  if (waiter.pause_end) return waiter.pause_end.endsWith("continued") ? "good" : "bad";
  if (waiter.paused_at) return waiter.started_at || waiter.status === "queued" ? "good" : STATUS_COLOUR[waiter.status];
  // Not reached: still to come, stopped before it, or skipped.
  return waiter.started_at ? "none" : STATUS_COLOUR[waiter.status];
}

/** A status as a coloured dot; its text is in the hover title and for screen readers. */
function StatusDot({ colour = "none", label }: { colour?: StatusColour; label: string }) {
  return <span className={"status-dot " + colour} role="img" title={label} aria-label={label} />;
}

/** A run of a set: switch between its runs, or see them all on the Compare page. */
function SetTabs({
  run,
  pauseTab,
  setPauseTab,
}: {
  run: Run;
  pauseTab: number | null;
  setPauseTab: (waiterId: number | null) => void;
}) {
  const navigate = useNavigate();
  const group = run.group!;
  return (
    <div className="tabs set-tabs" role="tablist" aria-label="Runs of this set">
      {group.map((member, index) => {
        // "Pause after" this run: a "Pause" tab between it and the next run.
        const next = group[index + 1];
        const waiting = next?.status === "paused";
        const selected = member.id === run.id && pauseTab === null;
        return (
          <Fragment key={member.id}>
            <button
              role="tab"
              aria-selected={selected}
              className={selected ? "active" : ""}
              onClick={() => {
                setPauseTab(null);
                navigate(`/runs/${member.id}`);
              }}
            >
              <TaskIcon kind="endpoint" /> {member.variant}
              <StatusDot colour={STATUS_COLOUR[member.status]} label={statusLabel(member.status)} />
            </button>
            {member.pause_after && next && (
              // A small tab of its own; its panel has the times and Continue.
              <button
                role="tab"
                aria-selected={pauseTab === next.id}
                className={"pause-tab" + (pauseTab === next.id ? " active" : "") + (waiting ? " waiting" : "")}
                onClick={() => setPauseTab(next.id)}
                title="Where the set waits for Continue"
              >
                <TaskIcon kind="pause" /> {member.pause_name || "Pause"}
                <StatusDot colour={pauseDot(next)} label={pauseStatus(next)} />
              </button>
            )}
          </Fragment>
        );
      })}
      <Button
        variant="outline"
        role="tab"
        aria-selected={false}
        onClick={() => navigate(`/compare?ids=${group.map((member) => member.id).join(",")}`)}
        title="All runs of this set on the Compare page"
      >
        All side by side →
      </Button>
    </div>
  );
}

/** Under the tabs of a set: when the open run or pause started and ended, and how long it took. */
function TabTimes({ run, pauseTab }: { run: Run; pauseTab: number | null }) {
  const waiter = run.group?.find((member) => member.id === pauseTab);
  const start = waiter ? waiter.paused_at : run.started_at;
  const end = waiter ? waiter.pause_ended_at : run.finished_at;
  const going = waiter ? waiter.status === "paused" : run.status === "running";
  let text: string;
  if (!start) text = waiter ? "Not reached" : "Not started";
  else if (going) text = `${fmtDate(start)} - now · ${fmtDurationWords(start, null)} so far`;
  else if (end) text = `${fmtDate(start)} - ${fmtDate(end)} · Took ${fmtDurationWords(start, end)}`;
  else text = `${fmtDate(start)} - end time not recorded`; // pauses from before 2026-11-29
  return <div className="chart-sub tab-times">{text}</div>;
}

/** Progress bar while the run waits or runs. */
function LiveProgress({ run }: { run: Run }) {
  const progressPercent = (run.live?.progress ?? 0) * 100;
  return (
    <div className="card">
      <div className="row justify-between mb-8">
        <b>{run.live?.text ?? (run.wait_reason || "Waiting in the queue…")}</b>
        {run.live && (
          <span className="muted">
            stage {run.live.stage} of {run.live.stages}
            <Info text={EXPLAIN.stage} /> · {fmt(run.live.progress * 100, 0)}%
          </span>
        )}
      </div>
      <div className="progress">
        <div style={{ width: `${progressPercent}%` }} />
      </div>
    </div>
  );
}

// ─── Results: tabs, average view, request results, server metrics ───────────

/** The results tabs and the view that is open: cold vs warm, average, or every repetition. */
function RunResults({
  run,
  samples,
  active,
  view,
  chooseView,
  serverSetup,
}: {
  run: Run;
  samples: Sample[];
  active: boolean;
  view: View | null;
  chooseView: (view: View) => void;
  serverSetup: ServerMetricsOptions;
}) {
  const levels = run.summary?.by_concurrency ?? [];
  const stages = run.stages ?? [];
  // KV cache filling: the levels are counts of unique prompts, and cold/warm is the main view.
  const cacheTest = isCacheTest(run.config!);
  const shownView: View = view ?? (cacheTest ? "cold-warm" : "average");
  const repetitionCount = Math.max(0, ...levels.map((level) => level.repetitions));

  let results: ReactNode;
  if (levels.length === 0) results = !active && <div className="card empty">This run has no results.</div>;
  else if (shownView === "repetitions" && repetitionCount > 1) results = <RepetitionsView run={run} stages={stages} />;
  else if (shownView === "cold-warm" && cacheTest) results = <ColdWarmView run={run} levels={levels} stages={stages} />;
  else
    results = (
      <AverageView
        run={run}
        levels={levels}
        stages={stages}
        samples={samples}
        serverSetup={serverSetup}
        repetitionCount={repetitionCount}
      />
    );

  return (
    <>
      {/* Tabs only when there is more than one repetition to look at. */}
      {levels.length > 0 && repetitionCount > 1 && (
        <Tabs
          label="Results view"
          active={shownView}
          onChange={chooseView}
          tabs={[
            { id: "cold-warm", label: "Cold vs warm", hidden: !cacheTest },
            { id: "average", label: "Average" },
            { id: "repetitions", label: `All repetitions (${repetitionCount})` },
          ]}
        />
      )}
      {results}
    </>
  );
}

/** "Average" tab: headline numbers, the request results, then the vLLM server metrics. */
function AverageView({
  run,
  levels,
  stages,
  samples,
  serverSetup,
  repetitionCount,
}: {
  run: Run;
  levels: Level[];
  stages: Stage[];
  samples: Sample[];
  serverSetup: ServerMetricsOptions;
  repetitionCount: number;
}) {
  const cacheTest = isCacheTest(run.config!);
  const wording = levelWording(cacheTest);
  return (
    <>
      <HeadlineTiles levels={levels} stages={stages} wording={wording} />
      {cacheTest && (
        <div className="alert info small">
          KV cache filling: this tab averages the cold repetition with the warm ones, which hides the cache effect.{" "}
          <b>Cold vs warm</b> shows them apart.
        </div>
      )}
      <div className="muted small">
        Each level was run {repetitionCount} time{repetitionCount === 1 ? "" : "s"}. Points and numbers are the{" "}
        <b>average</b>; the bars on the charts and the “±” values show the <b>variation between runs</b> (standard
        deviation). Hover a chart to see each value and the lowest and highest run above it.
        <Info text={EXPLAIN.std} />
      </div>
      <RequestResults run={run} levels={levels} stages={stages} wording={wording} cacheTest={cacheTest} />
      <ServerMetrics
        levels={levels}
        stages={stages}
        samples={samples}
        serverSetup={serverSetup}
        wording={wording}
        cacheTest={cacheTest}
      />
    </>
  );
}

/** The level with the highest output token rate (a missing value counts as 0). */
function peakLevel(levels: Level[]): Level | null {
  const throughput = (level: Level) => mean(level, "output_tokens_per_s") ?? 0;
  return levels.reduce<Level | null>(
    (best, level) => (!best || throughput(level) > throughput(best) ? level : best),
    null,
  );
}

/** The level with the lowest typical time to first token, skipping levels without one. */
function fastestLevel(levels: Level[]): Level | null {
  return levels.reduce<Level | null>((best, level) => {
    const ttft = mean(level, "ttft_ms_p50");
    return ttft !== null && (!best || ttft < mean(best, "ttft_ms_p50")!) ? level : best;
  }, null);
}

/** Four headline numbers: peak throughput, fastest first token, slow-request latency, requests sent. */
function HeadlineTiles({ levels, stages, wording }: { levels: Level[]; stages: Stage[]; wording: LevelWording }) {
  const peak = peakLevel(levels);
  const fastest = fastestLevel(levels);
  const totalRequests = stages.reduce((sum, stage) => sum + stage.metrics.requests, 0);
  const totalErrors = stages.reduce((sum, stage) => sum + stage.metrics.errors, 0);
  const errorPercent = (totalErrors / totalRequests) * 100;
  return (
    <div className="tiles">
      <Tile
        info={EXPLAIN.throughput}
        label="Peak throughput"
        value={fmt(peak && mean(peak, "output_tokens_per_s"))}
        unit="tok/s"
        sub={peak ? `at ${wording.at(peak.concurrency)}${spreadText(peak, "output_tokens_per_s")}` : ""}
      />
      <Tile
        info={EXPLAIN.ttft}
        label="Fastest first token (typical)"
        value={fmt(fastest && mean(fastest, "ttft_ms_p50"))}
        unit="ms"
        sub={fastest ? `at ${wording.at(fastest.concurrency)}${spreadText(fastest, "ttft_ms_p50")}` : ""}
      />
      <Tile
        info={EXPLAIN.latency + "\n" + EXPLAIN.percentiles}
        label="Slow-request latency (p95) at peak"
        value={fmt(peak && mean(peak, "latency_ms_p95"), 0)}
        unit="ms"
        sub="whole request"
      />
      <Tile
        info={EXPLAIN.errors}
        label="Requests sent"
        value={fmt(totalRequests, 0)}
        sub={totalErrors ? `${totalErrors} failed (${fmt(errorPercent, 1)}%)` : "no errors"}
      />
    </div>
  );
}

/** Columns of the "Every single run" list: one row per stage (a repetition at one level). */
function stageColumns(cacheTest: boolean): Column<Stage>[] {
  const numberColumn = (
    key: string,
    label: string,
    get: (stage: Stage) => number | null | undefined,
    decimals?: number,
    bold = false,
  ): Column<Stage> => ({
    key,
    label,
    num: true,
    value: get,
    filterText: (stage) => fmt(get(stage), decimals),
    render: (stage) => (bold ? <b>{fmt(get(stage), decimals)}</b> : fmt(get(stage), decimals)),
  });
  return [
    numberColumn("repetition", "Repetition", (stage) => stage.repetition, 0),
    numberColumn("concurrency", cacheTest ? "Unique prompts" : "Concurrent", (stage) => stage.concurrency, 0, true),
    numberColumn("requests", "Requests", (stage) => stage.metrics.requests, 0),
    numberColumn("errors", "Errors", (stage) => stage.metrics.errors, 0),
    numberColumn("duration", "Duration (s)", (stage) => stage.metrics.duration_s, 2),
    numberColumn("rps", "Req/s", (stage) => stage.metrics.requests_per_s, 2),
    numberColumn("tps", "Output tok/s", (stage) => stage.metrics.output_tokens_per_s),
    numberColumn("ttft50", "TTFT p50", (stage) => stage.metrics.ttft_ms_p50),
    numberColumn("ttft95", "TTFT p95", (stage) => stage.metrics.ttft_ms_p95),
    numberColumn("lat50", "Latency p50", (stage) => stage.metrics.latency_ms_p50, 0),
    numberColumn("lat95", "Latency p95", (stage) => stage.metrics.latency_ms_p95, 0),
    numberColumn("tokens", "Output tokens", (stage) => stage.metrics.completion_tokens, 0),
  ];
}

/** "Request results": measured from the outside by the engine (summary, latency, every single run). */
function RequestResults({
  run,
  levels,
  stages,
  wording,
  cacheTest,
}: {
  run: Run;
  levels: Level[];
  stages: Stage[];
  wording: LevelWording;
  cacheTest: boolean;
}) {
  const chartData = chartRows(levels);
  // Concurrency, then repetition order; the default sort by concurrency keeps it because sorting is stable.
  const stagesInOrder = [...stages].sort((a, b) => a.concurrency - b.concurrency || a.repetition - b.repetition);
  return (
    <>
      <h2 className="part-title">
        Request results
        <Info text="Measured from the outside by the benchmark engine: what a user of the endpoint experiences." />{" "}
        <span className="muted small">measured by {run.engine_label}</span>
      </h2>
      <Group title="Summary" sub="Throughput and the three waits: first token, between tokens, whole request" open>
        <div className="table-wrap">
          <table className="live">
            <thead>
              <tr>
                <th className="num">
                  {wording.head}
                  <Info text={cacheTest ? UNIQUE_INFO : EXPLAIN.concurrency} />
                </th>
                <th className="num">
                  Output tok/s
                  <Info text={EXPLAIN.throughput} />
                </th>
                <th className="num">
                  TTFT p50 (ms)
                  <Info text={EXPLAIN.ttft + "\n" + EXPLAIN.percentiles} />
                </th>
                <th className="num">TTFT p95 (ms)</th>
                <th className="num">
                  Latency p50 (ms)
                  <Info text={EXPLAIN.latency} />
                </th>
                <th className="num">Latency p95 (ms)</th>
                <th className="num">
                  Req/s
                  <Info text={EXPLAIN.rps} />
                </th>
                <th className="num">
                  Errors
                  <Info text={EXPLAIN.errors} />
                </th>
                <th className="num">Runs</th>
              </tr>
            </thead>
            <tbody>
              {levels.map((level) => (
                <tr key={level.concurrency}>
                  <td className="num">
                    <b>{level.concurrency}</b>
                  </td>
                  <td className="num">
                    <b>{meanWithSpread(level, "output_tokens_per_s")}</b>
                  </td>
                  <td className="num">{meanWithSpread(level, "ttft_ms_p50")}</td>
                  <td className="num">{meanWithSpread(level, "ttft_ms_p95")}</td>
                  <td className="num">{meanWithSpread(level, "latency_ms_p50", 0)}</td>
                  <td className="num">{meanWithSpread(level, "latency_ms_p95", 0)}</td>
                  <td className="num">{meanWithSpread(level, "requests_per_s", 2)}</td>
                  <td className="num">{fmt(mean(level, "error_rate", 100), 1)}%</td>
                  <td className="num">{level.repetitions}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="grid-2 summary-charts">
          <LineCard
            info={EXPLAIN.throughput + "\n" + EXPLAIN.std}
            title="Token throughput"
            goal={HIGHER_IS_BETTER}
            unit="tok/s"
            subtitle="Output tokens per second, all concurrent requests together"
            xKey="concurrency"
            xLabel={wording.axis}
            data={chartData}
            series={[{ key: "output_tokens_per_s", label: "Output tokens per second" }]}
          />
          <LineCard
            info={EXPLAIN.ttft + "\n" + EXPLAIN.percentiles}
            title="Time to first token"
            goal={LOWER_IS_BETTER}
            unit="ms"
            subtitle="Wait until the first token arrives"
            xKey="concurrency"
            xLabel={wording.axis}
            data={chartData}
            series={[
              { key: "ttft_ms_p50", label: "p50 (typical)" },
              { key: "ttft_ms_p95", label: "p95" },
              { key: "ttft_ms_p99", label: "p99 (slowest)" },
            ]}
          />
          <LineCard
            info={EXPLAIN.itl + "\n" + EXPLAIN.percentiles}
            title="Time between tokens"
            goal={LOWER_IS_BETTER}
            unit="ms"
            subtitle="Gap between two tokens of one answer"
            xKey="concurrency"
            xLabel={wording.axis}
            data={chartData}
            decimals={2}
            series={[
              { key: "itl_ms_p50", label: "p50 (typical)" },
              { key: "itl_ms_p95", label: "p95" },
              { key: "itl_ms_p99", label: "p99 (slowest)" },
            ]}
          />
          <LineCard
            info={EXPLAIN.latency + "\n" + EXPLAIN.percentiles}
            title="Request latency"
            goal={LOWER_IS_BETTER}
            unit="ms"
            subtitle="Send to last token"
            xKey="concurrency"
            xLabel={wording.axis}
            data={chartData}
            decimals={0}
            series={[
              { key: "latency_ms_p50", label: "p50" },
              { key: "latency_ms_p95", label: "p95" },
              { key: "latency_ms_p99", label: "p99" },
            ]}
          />
        </div>
      </Group>

      <Group title="Latency and streaming" sub="Speed of one stream, requests per second, more latency values">
        <div className="grid-2">
          <LineCard
            info={EXPLAIN.stream}
            title="Speed of a single stream"
            goal={HIGHER_IS_BETTER}
            unit="tok/s"
            subtitle="What one user sees after the first token"
            xKey="concurrency"
            xLabel={wording.axis}
            data={chartData}
            series={[{ key: "req_tokens_per_s_mean", label: "Mean" }]}
          />
          <LineCard
            info={EXPLAIN.rps}
            title="Requests per second"
            goal={HIGHER_IS_BETTER}
            unit="req/s"
            xKey="concurrency"
            xLabel={wording.axis}
            data={chartData}
            decimals={2}
            series={[{ key: "requests_per_s", label: "Completed" }]}
          />
        </div>
        <div className="table-wrap">
          <table className="live">
            <thead>
              <tr>
                <th className="num">{wording.head}</th>
                <th className="num">TTFT mean</th>
                <th className="num">TTFT p99</th>
                <th className="num">Latency mean</th>
                <th className="num">Latency p99</th>
                <th className="num">
                  Between tokens (ms)
                  <Info text={EXPLAIN.itl} />
                </th>
                <th className="num">
                  Stream tok/s
                  <Info text={EXPLAIN.stream} />
                </th>
                <th className="num">
                  Total tok/s
                  <Info text={TOTAL_TOKENS_INFO} />
                </th>
              </tr>
            </thead>
            <tbody>
              {levels.map((level) => (
                <tr key={level.concurrency}>
                  <td className="num">
                    <b>{level.concurrency}</b>
                  </td>
                  <td className="num">{meanWithSpread(level, "ttft_ms_mean")}</td>
                  <td className="num">{meanWithSpread(level, "ttft_ms_p99")}</td>
                  <td className="num">{meanWithSpread(level, "latency_ms_mean", 0)}</td>
                  <td className="num">{meanWithSpread(level, "latency_ms_p99", 0)}</td>
                  <td className="num">{meanWithSpread(level, "itl_ms_mean", 2)}</td>
                  <td className="num">{meanWithSpread(level, "req_tokens_per_s_mean")}</td>
                  <td className="num">{meanWithSpread(level, "total_tokens_per_s")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Group>

      <Group
        title={`Every single run (${stages.length} stages)`}
        sub="Each repetition on its own, to see how much they differ"
        info={EXPLAIN.stage}
      >
        <DataTable
          rows={stagesInOrder}
          columns={stageColumns(cacheTest)}
          rowKey={(stage) => stage.id}
          defaultSort={{ key: "concurrency", desc: false }}
          storageKey="run-stages"
          tableClassName="live"
        />
      </Group>
    </>
  );
}

/** Readings of the server over time, in chart keys (KV cache use in %). */
function timelineRows(samples: Sample[]): ChartRow[] {
  return samples.map((sample) => {
    const kvCacheShare = timelineValue(sample, "vllm:kv_cache_usage_perc", "kv_cache");
    return {
      t: sample.t,
      running: timelineValue(sample, "vllm:num_requests_running", "running"),
      waiting: timelineValue(sample, "vllm:num_requests_waiting", "waiting"),
      kv: kvCacheShare !== undefined ? kvCacheShare * 100 : undefined,
      gen: timelineValue(sample, "vllm:generation_tokens.per_s", "gen_tokens_per_s"),
    };
  });
}

/** "vLLM server metrics": headline tiles, charts per level, over time, and every recorded value. */
function ServerMetrics({
  levels,
  stages,
  samples,
  serverSetup,
  wording,
  cacheTest,
}: {
  levels: Level[];
  stages: Stage[];
  samples: Sample[];
  serverSetup: ServerMetricsOptions;
  wording: LevelWording;
  cacheTest: boolean;
}) {
  const serverKeys = [...new Set(levels.flatMap((level) => Object.keys(level.server ?? {})))].sort();
  const hasServer = serverKeys.length > 0;
  const recorded = (key: string) => levels.some((level) => level.server?.[key]);
  const serverChartData = serverRows(levels);
  const timeline = timelineRows(samples);
  const highest = (values: (number | null | undefined)[]) => Math.max(0, ...values.map((value) => value ?? 0));
  const kvCacheMaxPercent = highest([
    ...timeline.map((row) => row.kv),
    ...levels.map((level) => (level.server?.["vllm:kv_cache_usage_perc.max"]?.max ?? 0) * 100),
  ]);
  const waitingMax = highest(levels.map((level) => level.server?.["vllm:num_requests_waiting.max"]?.max));
  const preemptions = stages.reduce(
    (sum, stage) => sum + (stage.vllm?.counters?.["vllm:num_preemptions"]?.delta ?? 0),
    0,
  );
  const restartedAt = levels.filter((level) => level.server_restarted).map((level) => wording.at(level.concurrency));
  let setupNote = `${serverSetup.metrics.length || "all"} metrics, read every ${serverSetup.interval_s}s`;
  if (!serverSetup.enabled) setupNote = "switched off for this suite";
  else if (!hasServer) setupNote = "not available for this endpoint";

  return (
    <>
      <h2 className="part-title">
        vLLM server metrics
        <Info text={EXPLAIN.server} /> <span className="muted small">{setupNote}</span>
      </h2>
      {restartedAt.length > 0 && (
        <div className="alert warn-box">
          <b>⚠ The vLLM server restarted during a level</b> ({restartedAt.join(", ")}). Its server numbers there count
          from the restart, so they cover only part of that level. The request results are not affected.
        </div>
      )}
      {hasServer && (
        <>
          <div className="tiles">
            {recorded("vllm:kv_cache_usage_perc.max") && (
              <Tile
                info={EXPLAIN.kv}
                label="Max KV cache use"
                value={fmt(kvCacheMaxPercent, 1)}
                unit="%"
                sub="highest reading in any stage"
              />
            )}
            {recorded("vllm:num_requests_waiting.max") && (
              <Tile
                info="Requests the server had to queue because it was full. Above 0 means the server was the limit."
                label="Most requests waiting"
                value={fmt(waitingMax, 0)}
                sub="highest reading in any stage"
              />
            )}
            {recorded("vllm:num_preemptions.delta") && (
              <Tile
                info="Times the server paused a request to free memory. Above 0 means the server was overloaded."
                label="Preemptions"
                value={fmt(preemptions, 0)}
                sub="all stages together"
              />
            )}
            {recorded("vllm:prefix_cache_hit_rate.avg") && (
              <Tile
                info={CACHE_HIT_INFO}
                label="Prefix-cache hit rate"
                value={fmt(Math.max(...serverChartData.map((row) => row.cache_hit_pct ?? 0)), 1)}
                unit="%"
                sub="highest level"
              />
            )}
            {recorded("vllm:generation_tokens.per_s") && (
              <Tile
                info="Output tokens per second as the server itself counted them, at the busiest level."
                label="Server token rate (peak)"
                value={fmt(Math.max(...serverChartData.map((row) => row.gen_tps ?? 0)))}
                unit="tok/s"
                sub="vLLM's own count"
              />
            )}
          </div>
          <Group
            title="Inside the server"
            sub="Where time goes and how busy the server was, per level"
            info={EXPLAIN.server}
            open
          >
            <div className="grid-3">
              <LineCard
                info={EXPLAIN.queue}
                title="Where the server spends time"
                goal={LOWER_IS_BETTER}
                unit="ms"
                subtitle="Mean per request"
                xKey="concurrency"
                xLabel={wording.axis}
                data={serverChartData}
                series={[
                  { key: "queue_ms", label: "Queue" },
                  { key: "prefill_ms", label: "Prefill" },
                  { key: "decode_ms", label: "Decode" },
                ]}
              />
              <LineCard
                info="Measured inside the server, so network and HTTP time are not included."
                title="Server request times"
                goal={LOWER_IS_BETTER}
                unit="ms"
                subtitle="Mean per request"
                xKey="concurrency"
                xLabel={wording.axis}
                data={serverChartData}
                series={[
                  { key: "ttft_ms", label: "First token" },
                  { key: "e2e_ms", label: "Whole request" },
                ]}
              />
              <LineCard
                info="Tokens per second as the server counted them."
                title="Server token rate"
                goal={HIGHER_IS_BETTER}
                unit="tok/s"
                xKey="concurrency"
                xLabel={wording.axis}
                data={serverChartData}
                series={[
                  { key: "gen_tps", label: "Output" },
                  { key: "prompt_tps", label: "Prompt" },
                ]}
              />
              <LineCard
                info="Average number of requests the server was working on (running) or had queued (waiting) during each stage."
                title="Requests on the server"
                goal={WAITING_GOAL}
                unit="requests"
                subtitle="Average during each stage"
                xKey="concurrency"
                xLabel={wording.axis}
                data={serverChartData}
                series={[
                  { key: "running_avg", label: "Running" },
                  { key: "waiting_avg", label: "Waiting" },
                ]}
              />
              <LineCard
                info={EXPLAIN.itl}
                title="Time between tokens (server)"
                goal={LOWER_IS_BETTER}
                unit="ms"
                subtitle="Mean"
                xKey="concurrency"
                xLabel={wording.axis}
                data={serverChartData}
                decimals={2}
                series={[{ key: "itl_ms", label: "Between tokens" }]}
              />
              {recorded("vllm:prefix_cache_hit_rate.avg") && (
                <LineCard
                  info={CACHE_HIT_INFO}
                  title="Prefix-cache hit rate"
                  goal={HIGHER_IS_BETTER}
                  unit="%"
                  subtitle="Prompt tokens found in the cache"
                  xKey="concurrency"
                  xLabel={wording.axis}
                  data={serverChartData}
                  decimals={1}
                  series={[{ key: "cache_hit_pct", label: "Hit rate" }]}
                />
              )}
              <LineCard
                info={EXPLAIN.kv}
                title="Max KV cache use"
                goal={LOWER_IS_BETTER}
                unit="%"
                xKey="concurrency"
                xLabel={wording.axis}
                data={serverChartData}
                series={[{ key: "kv_max", label: "Max" }]}
              />
            </div>
          </Group>
          {timeline.length > 1 && <ServerOverTime timeline={timeline} />}
          <Group title={`All ${serverKeys.length} recorded server values`} sub="Per level, averaged over the runs">
            <div className="muted small">
              Change during each stage. Counters: <code>.delta</code> and <code>.per_s</code>. Histograms (seconds or
              tokens): <code>.mean .p50 .p95 .p99 .count</code>. Gauges: <code>.avg .max</code>.
            </div>
            <DataTable
              rows={serverKeys.map((key) => ({ key }))}
              rowKey={(row) => row.key}
              defaultSort={{ key: "metric", desc: false }}
              storageKey="run-server-values"
              columns={[
                {
                  key: "metric",
                  label: "Metric",
                  value: (row) => row.key,
                  render: (row) => <span className="mono">{row.key}</span>,
                },
                ...levels.map((level): Column<{ key: string }> => ({
                  key: `c${level.concurrency}`,
                  label: cacheTest ? `${level.concurrency} unique` : `c=${level.concurrency}`,
                  num: true,
                  value: (row) => serverMean(level, row.key),
                  filterText: (row) => fmt(serverMean(level, row.key), 4),
                  render: (row) => fmt(serverMean(level, row.key), 4),
                })),
              ]}
            />
          </Group>
        </>
      )}
    </>
  );
}

/** "Over time": requests, KV cache use and token rate at each reading of the server. */
function ServerOverTime({ timeline }: { timeline: ChartRow[] }) {
  const overTime = {
    xKey: "t",
    xLabel: "Second",
    subtitle: "Seconds since the run started",
    data: timeline,
    categorical: false,
  };
  return (
    <Group title="Over time" sub={`${timeline.length} readings during the stages`}>
      <div className="grid-3">
        <LineCard
          {...overTime}
          info={"Running: requests the server is working on.\nWaiting: requests queued because the server is full."}
          title="Requests on the server"
          goal={WAITING_GOAL}
          unit="requests"
          decimals={0}
          series={[
            { key: "running", label: "Running" },
            { key: "waiting", label: "Waiting" },
          ]}
        />
        <LineCard
          {...overTime}
          info={EXPLAIN.kv}
          title="KV cache use"
          goal={LOWER_IS_BETTER}
          unit="%"
          series={[{ key: "kv", label: "KV cache" }]}
        />
        <LineCard
          {...overTime}
          info="Output tokens per second between two readings, as the server counted them."
          title="Server token rate"
          goal={HIGHER_IS_BETTER}
          unit="tok/s"
          series={[{ key: "gen", label: "Output tokens" }]}
        />
      </div>
    </Group>
  );
}

// ─── Bottom of the page: errors, reproduce, suite settings ───────────────────

function TopErrors({ run }: { run: Run }) {
  const topErrors = run.summary?.top_errors ?? [];
  if (topErrors.length === 0) return null;
  return (
    <div className="card">
      <h2>Most common errors</h2>
      {topErrors.map((e) => (
        <div key={e.error} className="small">
          <b>{e.count}×</b> <span className="mono">{e.error}</span>
        </div>
      ))}
    </div>
  );
}

/** "Reproduce without the app": the exact engine command and its files. */
function ReproduceSection({ run }: { run: Run }) {
  const reproduce = run.summary!.reproduce!;
  const cacheTest = isCacheTest(run.config!);
  const downloadPrompts = (level: number, repetition: number) =>
    downloadFile(
      `/runs/${run.id}/prompts-file?concurrency=${level}&repetition=${repetition}`,
      cacheTest
        ? `prompts-${level}-unique-repetition-${repetition}.jsonl`
        : `prompts-level-${level}-repetition-${repetition}.jsonl`,
    );
  return (
    <details className="card">
      <summary>
        Reproduce without the app <span className="muted small">exact {run.engine_label} command and files</span>
      </summary>
      <div className="stack gap-8 mt-12">
        <div className="muted small">{reproduce.note}</div>
        {run.system_prompt_note && (
          <div className="small">
            <b>System prompt:</b> {run.system_prompt_note}
          </div>
        )}
        <CodeBlock title="Command" text={[reproduce.install, reproduce.command].filter(Boolean).join("\n")} />
        {Object.entries(reproduce.files).map(([name, content]) =>
          name === "prompts.jsonl" ? (
            // prompts.jsonl: a preview and a Download of one level and repetition, no Copy.
            <PromptFileBlock
              key={name}
              preview={content}
              levels={run.config ? levelsOf(run.config) : []}
              repetitions={run.config?.repetitions ?? 1}
              initialLevel={reproduce.level ?? reproduce.concurrency}
              levelLabel={cacheTest ? "Unique prompts" : "Level"}
              pictures={Boolean(run.config?.prompt_images?.length)}
              onDownload={downloadPrompts}
            />
          ) : (
            <CodeBlock key={name} title={name} text={content} />
          ),
        )}
      </div>
    </details>
  );
}

/** Prefix-cache line of the suite settings: the tags the run put before the prompts. */
function prefixCacheText(config: SuiteConfig): string {
  if (isCacheTest(config)) return "Unique tag per request: new tags for each count, the same for all its repetitions";
  if (!config.unique_prompts) return "Avoid prefix-cache hits: off (cache allowed)";
  const newTagsEvery = config.tags_per_level ? "level and repetition" : "repetition";
  return `Avoid prefix-cache hits: on (unique tag per request, new tags every ${newTagsEvery})`;
}

const PROMPT_LINES = 20; // same as -webkit-line-clamp of .prompt-lines
const PROMPT_PREVIEW_CHARS = 10_000; // more than 20 lines need, so a huge prompt does not slow the page

/** The first lines of the run's prompts, and a download of all of them (a file that Upload files in a prompt
 * set window reads). */
/** The Prompts box: its first prompts are loaded when "Suite settings used for this run" is opened. */
function PromptsUsed({ runId }: { runId: number }) {
  const { data: prompts, error } = useLoad(() => api<string[]>(`/runs/${runId}/prompts?first=true`), [runId]);
  let preview = "";
  for (const prompt of prompts ?? []) {
    preview += prompt.slice(0, PROMPT_PREVIEW_CHARS) + "\n";
    if (preview.length > PROMPT_PREVIEW_CHARS) break;
  }
  const firstLines = preview.slice(0, PROMPT_PREVIEW_CHARS).split("\n").slice(0, PROMPT_LINES).join("\n").trimEnd();
  const download = () => downloadFile(`/runs/${runId}/prompts`, `run-${runId}-prompts.jsonl`);
  return (
    <div className="stack gap-8">
      <div className="row gap-8">
        <Button variant="outline" size="sm" type="button" onClick={download}>
          Download prompts
        </Button>
        <span className="muted small">Shows up to {PROMPT_LINES} lines; the download has every prompt.</span>
      </div>
      <ErrorBox error={error} />
      {!prompts && !error ? <div className="muted">Loading…</div> : <div className="prompt-lines">{firstLines}</div>}
    </div>
  );
}

/** "Suite settings used for this run": the copy of the suite the run kept. */
function SuiteSettingsUsed({ run, serverSetup }: { run: Run; serverSetup: ServerMetricsOptions }) {
  const config = run.config!;
  const [open, setOpen] = useState(false);
  const cacheTest = isCacheTest(config);
  const serverMetricsText = serverSetup.enabled
    ? `${serverSetup.metrics.length ? serverSetup.metrics.join(", ") : "all"} · read every ${serverSetup.interval_s}s`
    : "off";
  return (
    <details className="card" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Suite settings used for this run</summary>
      <dl className="kv mt-12">
        <dt>Endpoint / model</dt>
        <dd>
          {run.endpoint_name} · {run.model}
        </dd>
        <dt>Endpoint URL</dt>
        <dd className="mono">{run.endpoint_url}</dd>
        <dt>Engine</dt>
        <dd>
          {run.summary?.engine_label ?? run.engine_label} {run.summary?.engine_version}
        </dd>
        <dt>API</dt>
        <dd>{config.api_mode}</dd>
        <dt>Load type</dt>
        <dd>{cacheTest ? "KV cache filling" : "Concurrency"}</dd>
        {cacheTest ? (
          <>
            <dt>Unique prompt counts</dt>
            <dd>{(config.cache_counts ?? []).join(", ")} (each count with all its repetitions before the next)</dd>
            <dt>Concurrency</dt>
            <dd>{config.cache_concurrency ?? 1}</dd>
          </>
        ) : (
          <>
            <dt>Concurrency levels</dt>
            <dd>{config.concurrency_levels.join(", ")}</dd>
          </>
        )}
        <dt>Load per level</dt>
        <dd>{describePerLevel(config)}</dd>
        <dt>Repetitions</dt>
        <dd>
          {config.repetitions}
          {cacheTest && ` (1 cold, ${config.repetitions - 1} warm)`}
        </dd>
        <dt>Max tokens / temperature</dt>
        <dd>
          {config.max_tokens} / {config.temperature}
        </dd>
        <dt>System prompt</dt>
        <dd title={config.system_prompt ? config.system_prompt.slice(0, 2000) : undefined}>
          {systemPromptText(config)}
        </dd>
        <dt>Warm-up requests</dt>
        <dd>{config.warmup_requests}</dd>
        <dt>Prefix cache</dt>
        <dd title={cacheNote(config).title}>{prefixCacheText(config)}</dd>
        <dt>Prompt order</dt>
        <dd>
          {config.random_order ? `Random, new at every ${cacheTest ? "count" : "level"} and repetition` : "List order"}
        </dd>
        <dt>Server metrics</dt>
        <dd>{serverMetricsText}</dd>
        <dt>Extra request fields</dt>
        <dd className="mono">{JSON.stringify(config.extra_body)}</dd>
        <dt>Prompts ({promptCount(config)})</dt>
        <dd>{open && <PromptsUsed runId={run.id} />}</dd>
      </dl>
    </details>
  );
}

// ─── Pause tab of a set ─────────────────────────────────────────────────────

/** The state of the pause before this run: still waiting, or who or what ended it. */
function pauseStatus(waiter: SetMember): string {
  if (waiter.status === "paused") {
    const note = pauseWaitNote(waiter.paused_until, waiter.pause_when_over, "sentence");
    return note ? `Waiting for Continue (${note})` : "Waiting for Continue";
  }
  if (!waiter.paused_at) return "Not reached";
  const who = waiter.pause_ended_by || "Someone";
  switch (waiter.pause_end) {
    case "continued":
      return `${who} pressed Continue`;
    case "cancelled":
      return `Canceled by ${who}`;
    case "timer_continued":
      return "Timer ran out (Continued)";
    case "timer_cancelled":
      return "Timer ran out (Canceled)";
    case "stopped":
      return "Stopped: an earlier run failed or the agent was removed";
    default: // it ended before this was recorded
      if (!waiter.started_at && waiter.status === "cancelled") return "Canceled";
      return !waiter.started_at && waiter.status === "failed" ? "Stopped" : "Continued";
  }
}

/** Panel of the "Pause" tab of a set: its state, when it ends, and Continue (its times are under the tabs). */
function PausePanel({
  group,
  waiterId,
  canContinue,
  onContinue,
}: {
  group: SetMember[];
  waiterId: number;
  canContinue: boolean;
  onContinue: (id: number) => void;
}) {
  const index = group.findIndex((g) => g.id === waiterId);
  const waiter = group[index],
    before = group[index - 1];
  if (!waiter || !before) return null;
  const waiting = waiter.status === "paused";
  return (
    <div className="card stack">
      <h2 className="row gap-8">
        <TaskIcon kind="pause" /> {before.pause_name || "Pause"}
      </h2>
      {waiting && (
        <div className="muted">
          The current run is paused. This run and any run queued on the selected agent will wait.
        </div>
      )}
      <dl className="kv">
        <dt>Status</dt>
        <dd>{pauseStatus(waiter)}</dd>
        {waiting && waiter.paused_until && (
          <>
            <dt>Pause ends</dt>
            <dd>{fmtDate(waiter.paused_until)}</dd>
          </>
        )}
      </dl>
      {waiting && canContinue && (
        <div>
          <Button type="button" onClick={() => onContinue(waiter.id)}>
            Continue
          </Button>
        </div>
      )}
    </div>
  );
}
