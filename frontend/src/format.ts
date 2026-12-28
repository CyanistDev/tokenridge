// How numbers, dates, names and results are shown.
import { Level, SuiteConfig } from "./types";

/** True for a suite or run with Load type "KV cache filling". */
export const isCacheTest = (c?: { load_type?: string } | null) => c?.load_type === "kv_cache";

/** The levels of a suite or run: unique prompt counts (KV cache filling) or concurrency levels. */
export const levelsOf = (c: SuiteConfig): number[] => (isCacheTest(c) ? (c.cache_counts ?? []) : c.concurrency_levels);

/** Name of the load type, for columns and the run page. */
export const loadTypeLabel = (c?: { load_type?: string; load_mode?: string } | null) =>
  isCacheTest(c)
    ? "KV cache filling"
    : // Concurrency also names what each level sends, e.g. "Concurrency (Each prompt once)".
      c?.load_mode && LOAD_MODE_NAMES[c.load_mode]
      ? `Concurrency (${LOAD_MODE_NAMES[c.load_mode]})`
      : "Concurrency";

/** What each concurrency level sends ("Each prompt once"), or "" for KV cache filling and older runs. */
export const loadModeName = (c?: { load_type?: string; load_mode?: string } | null) =>
  !isCacheTest(c) && c?.load_mode ? (LOAD_MODE_NAMES[c.load_mode] ?? "") : "";

/** "Each level sends" choices by their saved value, as the suite window names them. */
const LOAD_MODE_NAMES: Record<string, string> = {
  prompts: "Each prompt once",
  requests: "A fixed number of requests",
  per_stream: "Each prompt × concurrency",
  duration: "For a fixed time",
};

/** "Concurrency 1, 2, 4" or "Unique prompts 10, 20, 50" (KV cache filling). */
export const levelsText = (c: SuiteConfig): string =>
  `${isCacheTest(c) ? "Unique prompts" : "Concurrency"} ${levelsOf(c).join(", ")}`;

/** The "Avoid prefix-cache hits" setting of a run, as a short note for run details and Compare. */
export function cacheNote(config: { unique_prompts?: boolean; load_type?: string }): { text: string; title: string } {
  if (isCacheTest(config))
    return {
      text: "tags per count",
      title:
        "KV cache filling: every count of unique prompts had new tags, the same for all its repetitions, so repetitions 2 and later could be served from the prefix cache.",
    };
  return config.unique_prompts
    ? {
        text: "unique tags",
        title:
          "Avoid prefix-cache hits was on: every request had its own random tag, so vLLM could not reuse cached prompt beginnings inside a level.",
      }
    : {
        text: "cache allowed",
        title:
          "Avoid prefix-cache hits was off: repeated prompts could be served from vLLM's prefix cache, which makes time to first token look better than in real use.",
      };
}

/** Rough token count for a text: about 4 characters per token in English. */
export const approxTokens = (characters: number) => Math.ceil(characters / 4);

/** Name of a run as shown in titles and legends: "name · label" for a run with a label. */
export const runTitle = (run: { name: string; variant?: string }) =>
  run.variant ? `${run.name} · ${run.variant}` : run.name;

/** How a run status is shown: the stored names, except "saved" (Save for later), shown as "never run". */
export function statusLabel(status: string): string {
  return status === "saved" ? "never run" : status;
}

/** Runs that still have to start, continue or end. */
export const UNFINISHED = ["queued", "running", "paused"];

export type StatusColour = "good" | "busy" | "waiting" | "bad" | "none";

/** Green: done well. Teal (as in the status badge): running. Yellow: waiting. Red: canceled or failed. */
export const STATUS_COLOUR: Record<string, StatusColour> = {
  completed: "good",
  running: "busy",
  queued: "waiting",
  paused: "waiting",
  saved: "waiting",
  cancelled: "bad",
  failed: "bad",
};

/** Status of a set: running or queued while any of its runs is; completed when all are. */
export function statusOfSet(runs: { status: string }[]): string {
  const has = (status: string) => runs.some((r) => r.status === status);
  if (has("running")) return "running";
  if (has("paused")) return "paused"; // waits for Continue after a "Pause after" line
  if (runs.every((r) => r.status === "saved")) return "saved"; // saved for later, waits for Run
  if (has("queued")) return "queued";
  if (runs.every((r) => r.status === "completed")) return "completed";
  return has("failed") ? "failed" : "cancelled";
}

// One formatter per number of decimals: toLocaleString with options builds a new one on every call, which
// took 0.8 s for the 10,000 numbers of a 5,000-prompt set (CPU 4× slower).
const numberFormats = new Map<number, Intl.NumberFormat>();

export function fmt(value: number | null | undefined, decimals = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "–";
  let format = numberFormats.get(decimals);
  if (!format) {
    format = new Intl.NumberFormat("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
    numberFormats.set(decimals, format);
  }
  return format.format(value);
}

/** The one way dates are shown: always day.month.year and a 24-hour clock, whatever the
 *  browser's language.
 *  long: "30.12.2026 23:10:05" (run pages, hover titles); minutes: "30.12.2026 23:10" (planned
 *  start times, set to the minute); short and compact: "30.12.26 23:10" (lists, time pickers);
 *  date: "30.12.2026", a day without a time (certificate expiry), read in UTC so the day does not shift. */
export function fmtDate(
  iso: string | null | undefined,
  style: "long" | "minutes" | "short" | "date" | "compact" = "long",
): string {
  if (!iso) return "–";
  const d = new Date(iso);
  const two = (n: number) => String(n).padStart(2, "0");
  if (style === "date") return `${two(d.getUTCDate())}.${two(d.getUTCMonth() + 1)}.${d.getUTCFullYear()}`;
  const year = style === "short" || style === "compact" ? two(d.getFullYear() % 100) : String(d.getFullYear());
  const day = `${two(d.getDate())}.${two(d.getMonth() + 1)}.${year}`;
  const time = `${two(d.getHours())}:${two(d.getMinutes())}`;
  return style === "long" ? `${day} ${time}:${two(d.getSeconds())}` : `${day} ${time}`;
}

/** "AIPerf" for "NVIDIA AIPerf": the engine's name without its maker, for narrow columns. */
export const shortEngineName = (label: string) => label.replace(/^NVIDIA /, "");

/** How many prompts a suite or run sends: given by the server, or counted (texts typed in the window). */
export const promptCount = (c: { prompts: string[]; prompt_count?: number }) => c.prompt_count ?? c.prompts.length;

export function fmtDuration(start: string | null, end: string | null): string {
  if (!start) return "–";
  const seconds = Math.max(
    0,
    Math.round(((end ? new Date(end) : new Date()).getTime() - new Date(start).getTime()) / 1000),
  );
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

/** "1 hour 2 minutes 5 seconds": a duration in words (parts that are 0 are left out). */
export function fmtDurationWords(start: string, end: string | null): string {
  const total = Math.max(
    0,
    Math.round(((end ? new Date(end) : new Date()).getTime() - new Date(start).getTime()) / 1000),
  );
  const parts: [number, string][] = [
    [Math.floor(total / 3600), "hour"],
    [Math.floor((total % 3600) / 60), "minute"],
    [total % 60, "second"],
  ];
  const words = parts.filter(([n]) => n > 0).map(([n, unit]) => `${n} ${unit}${n === 1 ? "" : "s"}`);
  return words.join(" ") || "0 seconds";
}

export const mean = (level: Level, key: string, scale = 1): number | null =>
  level.metrics[key] ? level.metrics[key].mean * scale : null;

/** Same for a vLLM server value, e.g. serverMean(level, "vllm:generation_tokens.per_s"). */
export const serverMean = (level: Level, key: string, scale = 1): number | null =>
  level.server?.[key] ? level.server[key].mean * scale : null;

/** What happens when a paused set's wait for Continue is over, in whole minutes:
 *  "Auto continue in 42 min" or "Cancelled in 42 min" (Settings -> Tasks decides which);
 *  as part of a sentence: "will auto continue in 42 min". */
export function pauseWaitNote(
  pausedUntil: string | null | undefined,
  whenOver: string | null | undefined,
  style: "short" | "sentence" = "short",
): string {
  if (!pausedUntil) return "";
  const minutes = Math.max(1, Math.ceil((new Date(pausedUntil).getTime() - Date.now()) / 60000));
  if (style === "sentence") {
    return `will ${whenOver === "cancel" ? "cancel the rest" : "auto continue"} in ${minutes} min`;
  }
  return `${whenOver === "cancel" ? "Cancelled" : "Auto continue"} in ${minutes} min`;
}

/** A run's system prompt in a few words: "None", "Helpful assistant (28 characters)" or "Custom (120 characters)".
 *  Completions requests send none, whatever the suite chose. */
export function systemPromptText(config: {
  api_mode: string;
  system_prompt: string;
  system_prompt_length?: number;
  system_prompt_name?: string;
}): string {
  const length = config.system_prompt_length ?? config.system_prompt.length;
  if (config.api_mode !== "chat" || !length) return "None";
  const size = `${fmt(length, 0)} characters`;
  return `${config.system_prompt_name || "Custom"} (${size})`;
}

/** 2_400 -> "2 KB", 3_500_000 -> "3.3 MB" (sizes of files, pictures, the database). */
export function sizeText(bytes: number | null): string {
  if (bytes === null) return "unknown";
  if (bytes < 1024 * 1024) return `${fmt(bytes / 1024, 0)} KB`;
  if (bytes < 1024 ** 3) return `${fmt(bytes / 1024 ** 2, 1)} MB`;
  return `${fmt(bytes / 1024 ** 3, 2)} GB`;
}

/** Newest (highest id) first, built-in items mixed in by their id: the order of pickers.
 * Lists keep the server's order instead (your own items first, built-ins at the bottom). */
export function newestFirst<T extends { id: number }>(items: T[] | null | undefined): T[] {
  return [...(items ?? [])].sort((a, b) => b.id - a.id);
}
