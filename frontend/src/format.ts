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
    : // Concurrency also names what each level sends (owner, 2026-11-24), e.g. "Concurrency (Each prompt once)".
      c?.load_mode && LOAD_MODE_NAMES[c.load_mode]
      ? `Concurrency (${LOAD_MODE_NAMES[c.load_mode]})`
      : "Concurrency";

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

/** How a run status is shown: the stored names, except "saved" (Save for later), shown as "never run" (owner). */
export function statusLabel(status: string): string {
  return status === "saved" ? "never run" : status;
}

export function fmt(value: number | null | undefined, decimals = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "–";
  return value.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

/** The one way dates are shown, in the browser's own format.
 *  long: date and time with seconds (lists, run pages); short: e.g. "11/24/26, 9:05 AM" (time pickers);
 *  date: a day without a time (certificate expiry), read in UTC so the day does not shift. */
export function fmtDate(iso: string | null | undefined, style: "long" | "short" | "date" = "long"): string {
  if (!iso) return "–";
  if (style === "date") return new Date(iso).toLocaleDateString([], { timeZone: "UTC" });
  return style === "short"
    ? new Date(iso).toLocaleString([], { dateStyle: "short", timeStyle: "short" })
    : new Date(iso).toLocaleString();
}

export function fmtDuration(start: string | null, end: string | null): string {
  if (!start) return "–";
  const seconds = Math.max(
    0,
    Math.round(((end ? new Date(end) : new Date()).getTime() - new Date(start).getTime()) / 1000),
  );
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

export const mean = (level: Level, key: string, scale = 1): number | null =>
  level.metrics[key] ? level.metrics[key].mean * scale : null;

/** Same for a vLLM server value, e.g. serverMean(level, "vllm:generation_tokens.per_s"). */
export const serverMean = (level: Level, key: string, scale = 1): number | null =>
  level.server?.[key] ? level.server[key].mean * scale : null;

/** What happens when a paused set's wait for Continue is over, in whole minutes:
 *  "Auto continue in 42 min" or "Cancelled in 42 min" (Settings -> Pauses decides which). */
export function pauseWaitNote(pausedUntil: string | null | undefined, whenOver: string | null | undefined): string {
  if (!pausedUntil) return "";
  const minutes = Math.max(1, Math.ceil((new Date(pausedUntil).getTime() - Date.now()) / 60000));
  return `${whenOver === "cancel" ? "Cancelled" : "Auto continue"} in ${minutes} min`;
}
