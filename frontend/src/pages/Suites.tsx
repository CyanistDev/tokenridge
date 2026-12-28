import { FormEvent, useEffect, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import { api, can, downloadFile } from "../api";
import { NAME_MAX, TEXT_MAX, ENGINE_LABELS, PROMPT_MAX } from "../constants";
import { approxTokens, isCacheTest, levelsOf, loadTypeLabel, fmt, fmtDate, newestFirst, promptCount } from "../format";
import { EXPLAIN, REQUEST_FIELDS_WARNING } from "../texts";
import {
  Endpoint,
  EngineInfo,
  Reproduce,
  PromptSet,
  ServerMetricInfo,
  ServerMetricsOptions,
  Suite,
  SuiteConfig,
  SystemPrompt,
  User,
} from "../types";
import {
  CharCount,
  Column,
  CommandText,
  CopyButton,
  DataTable,
  ErrorBox,
  Field,
  HoverTip,
  Info,
  MassDelete,
  Modal,
  NumberInput,
  PromptFileBlock,
  RevisionsButton,
  AgentSelect,
  SearchSelect,
  Tabs,
  useDialog,
  useHashTab,
  useAction,
  useLoad,
  idColumn,
} from "../components";
import { PromptSetsTab } from "./PromptSets";
import { PromptSetKindIcon, setKindText } from "../components/PromptPictures";
import { SYSTEM_PROMPT_INFO, SystemPromptsTab } from "./SystemPrompts";
import { AskAiButton } from "../components/AiPanel";
import { useAiForm, useAiPage } from "../ai";
import { Button } from "@/components/ui/button";

// ─── Defaults ───────────────────────────────────────────────────────────────

const DEFAULTS: SuiteConfig = {
  engine: "guidellm",
  guidellm: { warmup_fraction: 0, cooldown_fraction: 0, http2: true },
  aiperf: { request_rate: 0, arrival_pattern: "constant", workers_max: 8, use_server_token_count: true, tokenizer: "" },
  api_mode: "chat",
  system_prompt_source: "none",
  system_prompt_id: null,
  system_prompt: "",
  prompts: ["Explain what a load balancer does in three sentences."],
  prompt_source: "saved",
  prompt_set_ids: [], // new suites start on prompt sets
  max_tokens: 128,
  temperature: 0,
  concurrency_levels: [1, 2, 4, 8],
  load_mode: "duration",
  requests_per_level: 20,
  requests_factor: 2,
  requests_min: null,
  duration_seconds: 120,
  repetitions: 3,
  warmup_requests: 5,
  request_timeout_s: 120,
  cooldown_s: 1,
  extra_body: {},
  vllm: { enabled: false, interval_s: 1, metrics: [] }, // off by default; metrics: filled with the defaults from the server
  unique_prompts: false, // suites saved before the switch existed keep their behaviour; new suites: see SuiteForm
  random_order: false, // the same for "Randomized prompt order"
  load_type: "concurrency",
  cache_counts: [10, 20, 50, 100, 1000],
  cache_concurrency: 1,
};

/** Values a suite switches to the first time its Load type becomes "KV cache filling"
 * : short answers (output tokens fill the cache too), no warm-up, list order. */
const CACHE_TEST_START: Partial<SuiteConfig> = { max_tokens: 16, warmup_requests: 0, random_order: false };

export const LOAD_TYPE_OPTIONS = [
  { value: "concurrency", label: "Concurrency" },
  { value: "kv_cache", label: "KV cache filling" },
];

/** The values a suite takes when it becomes KV cache filling: its own starting values (at least 2
 *  repetitions), for a new suite from Settings -> Suite defaults, KV cache filling section. */
function cacheStart(config: SuiteConfig, cacheDefaults?: Partial<SuiteConfig>): Partial<SuiteConfig> {
  return { ...CACHE_TEST_START, repetitions: Math.max(2, config.repetitions), ...cacheDefaults };
}

/** The values the load type switch keeps for the other type (so switching back gives them again). */
const sharedValues = (config: SuiteConfig): Partial<SuiteConfig> => ({
  max_tokens: config.max_tokens,
  warmup_requests: config.warmup_requests,
  random_order: config.random_order,
  repetitions: config.repetitions,
});

/** Settings -> Suite defaults: the concurrency values, and the KV cache filling section. */
type SuiteStartDefaults = Partial<SuiteConfig> & { kv_cache?: Partial<SuiteConfig> };

/** The defaults without the KV cache section (that section is used when the load type changes). */
function concurrencyDefaults(defaults?: SuiteStartDefaults): Partial<SuiteConfig> | undefined {
  if (!defaults) return undefined;
  const copy = { ...defaults };
  delete copy.kv_cache;
  delete copy.load_type;
  return copy;
}

// ─── Switches and help texts shared with Suite defaults ─────────────────────

/** Plain text of the "Avoid prefix-cache hits" help (screen readers); the panel shows UniquePromptsHelp. */
const UNIQUE_PROMPTS_INFO =
  "Avoid prefix-cache hits. vLLM skips reading prompt beginnings it has seen before, so repeated prompts look faster than in real use. On: every request gets a random tag such as [k3f9a2] before its prompt. Every repetition gets new tags, used for all its levels; they are not saved.";

const PICTURE_COPIES_TEXT =
  "vLLM also remembers pictures it has read. With this switch on, every request also gets its own copy of each picture with one pixel changed (made on the agent for each level, saved as JPEG, not kept).";

/** "Avoid prefix-cache hits" and the prompts' pictures (the note under prompt sets with pictures). */
const PICTURE_COPIES_INFO =
  "Pictures and the cache: vLLM remembers pictures it has read, so repeated pictures look faster than in real use.\nAvoid prefix-cache hits on: every request also gets its own copy of each picture, with one pixel changed (made on the agent for each level, saved as JPEG, not kept).\nOff: the same picture files are sent every time.";

/** The "Avoid prefix-cache hits" help: sections with bold headings and lines between. */
function UniquePromptsHelp() {
  return (
    <>
      <span>
        vLLM remembers the beginning of prompts it has already read (<i>prefix caching</i>) and skips reading that part
        again. When the same prompts repeat in a test, answers start sooner and throughput looks better than in real
        use.
      </span>
      <hr />
      <span>
        <b>On:</b> every request gets a random tag of 6 letters and digits before its prompt, e.g. <code>[k3f9a2]</code>
        , so no two requests of a level share their beginning. A system prompt stays in front of the tag and can still
        be cached, as in real use. Warm-up requests get tags of their own. Works the same for both engines.
      </span>
      <hr />
      <span>
        <b>Pictures:</b> {PICTURE_COPIES_TEXT}
      </span>
      <hr />
      <span>
        <b>Off:</b> prompts are sent as they are; repeated prompts can be served from the cache.
      </span>
      <hr />
      <span>
        <b>How many tagged prompts:</b>
      </span>
      <ul className="tip-list">
        <li>
          <b>For a fixed time:</b> multiplier × highest level × seconds, at least 1,000. Example: 2 × 20 × 60 s = 2,400.
          Example: 2 × 1 × 60 s = 120, so 1,000. If they run out, GuideLLM ends the level early and AIPerf starts the
          list again (tags repeat).
        </li>
        <li>
          <b>Each prompt once:</b> one per prompt. Example: 150 prompts at 20 concurrent = 150 tagged prompts, 20 in
          flight at a time (not 150 × 20 = 3,000).
        </li>
        <li>
          <b>A fixed number of requests:</b> as many as one level sends (multiplier × highest level, or your own
          number).
        </li>
        <li>
          <b>Each prompt × concurrency:</b> prompts × highest level, e.g. 150 × 20 = 3,000.
        </li>
      </ul>
      <hr />
      <span>
        <b>Repetitions and levels:</b>
      </span>
      <ul className="tip-list">
        <li>
          <b>Each level has different tags on:</b> every level of every repetition gets new random tags, so no stage can
          hit the cache with another stage's prompts.
        </li>
        <li>
          <b>Off:</b> every repetition gets new tags, but the levels of one repetition send the same tagged prompts
          again, so those can still hit the cache if the server has not cleared it.
        </li>
        <li>
          <b>Not saved:</b> a run makes its tags while it runs; they never go into the database and its temporary files
          are deleted after each level. Show command's preview shows <code>[xxxxxx]</code>; its Download makes real tags
          for the level and repetition you pick.
        </li>
      </ul>
    </>
  );
}

/** The switch with its red "Important" note, ⓘ and small text (suite window and Suite defaults). */
export function UniquePromptsSwitch({
  checked,
  onChange,
  perLevel,
  onPerLevel,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  perLevel: boolean;
  onPerLevel: (value: boolean) => void;
}) {
  return (
    <div className="full stack-tight">
      <label className="check">
        <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
        Avoid prefix-cache hits (unique tag per request)
        <span className="important-note">Important</span>
        <Info text={UNIQUE_PROMPTS_INFO} content={<UniquePromptsHelp />} wide />
      </label>
      {/* Sub-option, one step in; greyed out while the main switch is off. */}
      <label className={"check sub-option" + (checked ? "" : " is-off")}>
        <input type="checkbox" checked={perLevel} disabled={!checked} onChange={(e) => onPerLevel(e.target.checked)} />
        Each level has different tags
        <Info
          text={
            "On: every level gets new random tags, so no stage can hit the cache with the prompts of another.\nOff: the levels of one repetition send the same tagged prompts. Every repetition always gets new tags."
          }
        />
      </label>
      <span className="hint">
        {!checked
          ? "Off: prompts are sent without tags."
          : `${perLevel ? "Every level and repetition" : "Every repetition"} gets new random tags. They are not saved; Show command's Download makes them for one level and repetition.`}
      </span>
    </div>
  );
}
/** "Randomized prompt order for each level and repetition", with its help. */
export function RandomOrderSwitch({
  checked,
  onChange,
  cacheTest = false,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  cacheTest?: boolean;
}) {
  return (
    <div className="full stack-tight">
      <label className="check">
        <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
        Randomized prompt order for each level and repetition
        {cacheTest ? (
          <Info text={CACHE_ORDER_INFO} content={<CacheOrderHelp />} />
        ) : (
          <Info text={RANDOM_ORDER_INFO} content={<RandomOrderHelp />} />
        )}
      </label>
      {/* KV cache filling: no hint when off; the ⓘ explains it. */}
      {!(cacheTest && !checked) && (
        <span className="hint">
          {cacheTest
            ? "Every count and repetition sends its tagged prompts in a new random order: a gradual drop once the cache is full."
            : checked
              ? "Every level and repetition sends the prompts in a new random order."
              : "Off: every level sends the prompts in list order."}
        </span>
      )}
    </div>
  );
}
const CACHE_ORDER_INFO =
  "Off (default): list order, a sharp cliff once the cache is full.\nOn: a new random order every repetition, a gradual drop closer to real traffic.";
/** Help of "Randomized prompt order" for KV cache filling (off by default). */
function CacheOrderHelp() {
  return (
    <>
      <span>
        The order in which a count's tagged prompts are sent each repetition. Only the order changes: the warm
        repetitions send the same tagged prompts as the cold one.
      </span>
      <ul className="tip-list">
        <li>
          <b>Off (default):</b> list order every time. The server drops the oldest cached prompts first, so once a count
          no longer fits, every repeat comes too late and misses: a <b>sharp cliff</b> that shows the cache size
          clearly.
        </li>
        <li>
          <b>On:</b> a new random order every repetition. Some prompts are still cached when they come back, so the hit
          rate falls <b>gradually</b> as the count grows, which is closer to real traffic.
        </li>
      </ul>
    </>
  );
}
const RANDOM_ORDER_INFO =
  "On: every level of every repetition sends the prompts in a new random order.\nOff: always in list order.";
function RandomOrderHelp() {
  return (
    <>
      <span>The order in which the prompts are sent:</span>
      <ul className="tip-list">
        <li>
          <b>On:</b> every level of every repetition gets a new random order, so a level does not always start with the
          same prompts (for example the shortest ones).
        </li>
        <li>
          <b>Off:</b> every level sends the prompts in list order, set by set.
        </li>
        <li>
          <b>Fair:</b> each prompt is still sent equally often; when a level goes round the list several times, every
          round is shuffled on its own.
        </li>
        <li>
          <b>Show command:</b> the preview is in list order; Download gives the file of one level and repetition in its
          random order.
        </li>
      </ul>
    </>
  );
}

// ─── Load help texts and warnings ───────────────────────────────────────────

/** Levels above this many requests get a warning: big prompt files and long, heavy stages. */
const BIG_LEVEL = 50000;
const BIG_LEVEL_WARNING =
  "Over 50,000 requests in one level:\nPerformance: the stage runs long and puts a heavy load on the server.\nResource usage: the app's CPU and memory use will be high.\nLarge files: a big prompt file has to be created for the level.";

/** Plain text of the "Each level sends" help (screen readers); the panel shows LoadModeHelp. */
const LOAD_MODE_INFO =
  "What each concurrency level sends: for a fixed time, each prompt once, a fixed number of requests, or each prompt × concurrency.";

/** The "Each level sends" help: one bullet per type, the type name in bold. */
function LoadModeHelp() {
  return (
    <>
      <span>What each concurrency level sends:</span>
      <ul className="tip-list">
        <li>
          <b>For a fixed time:</b> keep sending for that many minutes (good for long, steady measurements).
        </li>
        <li>
          <b>Each prompt once:</b> every level sends every prompt one time, so all prompts are tested equally.
        </li>
        <li>
          <b>A fixed number of requests:</b> stop after that many requests, going round the prompt list. Either a
          concurrency multiplier (each level sends × its concurrency, default × 2, raised to the Min, default the prompt
          count) or a number you type (Custom).
        </li>
        <li>
          <b>Each prompt × concurrency:</b> every concurrent request sends every prompt once, e.g. 100 prompts at 50
          concurrent = 5,000 requests. Closest to many real users at high concurrency.
        </li>
      </ul>
    </>
  );
}

const ROUGH_TOKENS_INFO =
  "A rough guess: the prompts' characters ÷ 4.\nThe real count depends on the model's tokenizer and can be up to about twice as high: code, numbers and languages other than English take more tokens.\nExample: one suite showed about 33,000 here and the model counted 56,719.";

/** Warning for a level that sends fewer requests than there are prompts. */
const fewerThanPrompts = (total: number, prompts: number) =>
  `Fewer requests than prompts: only the first ${fmt(total, 0)} of ${fmt(prompts, 0)} prompts are sent at this level, so the others are not tested.`;

/** Warning for a level whose concurrency is higher than the requests it sends. */
const fewerThanConcurrency = (total: number, level: number) =>
  `Fewer requests than concurrency: only ${fmt(total, 0)} requests are sent, so at most ${fmt(total, 0)} are in flight at once, not ${fmt(level, 0)}.`;

/** Warnings of one cell of "Total requests per level", one line each (shown as bullets). */
function levelWarnings(total: number, level: number, prompts: number): string {
  const lines: string[] = [];
  if (total > BIG_LEVEL) lines.push(BIG_LEVEL_WARNING); // first: its intro line leads
  if (total < prompts) lines.push(fewerThanPrompts(total, prompts));
  if (total < level) lines.push(fewerThanConcurrency(total, level));
  return lines.join("\n");
}

/** Plain text of the "Load type" help (screen readers); the panel shows LoadTypeHelp. */
const LOAD_TYPE_INFO =
  "Concurrency: how the server copes with many requests at once.\nKV cache filling: at how many unique prompts the server's prefix cache stops holding them.";

/** The "Load type" help: one bullet per type, the type name in bold. */
function LoadTypeHelp() {
  return (
    <>
      <span>What the test measures:</span>
      <ul className="tip-list">
        <li>
          <b>Concurrency:</b> how the server copes with many requests at once. Each level keeps that many requests in
          flight.
        </li>
        <li>
          <b>KV cache filling:</b> how many different prompts the server's prefix cache can hold. Each count of unique
          prompts (e.g. 10, 20, 50, 100, 1000) is made from your prompts, copied until there are that many, each copy
          with its own tag. The same tagged prompts are then sent once per repetition: repetition 1 fills the cache (
          <b>cold</b>), later ones show whether it still held them (<b>warm</b>). When the warm repetitions get as slow
          as the cold one, the cache is full.
        </li>
        <li>
          <b>Switching:</b> the other type's settings are kept, so you can switch back.
        </li>
      </ul>
    </>
  );
}

// ─── KV cache filling options ───────────────────────────────────────────────

/** "KV cache filling" options: fixed tags per count, counts, one concurrency,
 *  the size of each count and the repetitions (1 cold, the rest warm). */
function CacheFillingOptions({
  config,
  set,
  counts,
  setCounts,
  countList,
  countTokens,
  promptCount,
}: {
  config: SuiteConfig;
  set: (key: keyof SuiteConfig, value: unknown) => void;
  counts: string;
  setCounts: (v: string) => void;
  countList: string[];
  countTokens: (count: number) => number;
  promptCount: number;
}) {
  const valid = countList.map(Number).filter((n) => n > 0);
  return (
    <>
      {/* Tags are what makes the copies unique, so they are always on and shown as fixed values. */}
      <div className="full stack-tight">
        {/* Only the switch and its name are greyed out (ticked, can't be changed); the ⓘ stays easy to see. */}
        <label className="check">
          <span className="check-locked">
            <input type="checkbox" checked disabled />
            Avoid prefix-cache hits (unique tag per request)
          </span>
          <Info
            text={
              "Always on for KV cache filling:\nWhy: the copies of a prompt only count as different prompts when each has its own tag.\nSystem prompt: stays in front of the tag and can still be cached."
            }
          />
        </label>
        <div className="field fixed-value sub-option">
          <span className="field-label">
            Tags per count
            <Info text={TAGS_PER_COUNT_INFO} content={<TagsPerCountHelp />} />
          </span>
          <span>New tags for each count, the same tags for all its repetitions</span>
        </div>
      </div>
      <RandomOrderSwitch checked={!!config.random_order} onChange={(v) => set("random_order", v)} cacheTest />
      <Field
        label="Unique prompt counts to test"
        full
        info={
          "How many different prompts each test step sends; each count is tested on its own, from small to large.\nMade from your prompts: copied until there are that many, each copy with its own tag.\nExample: 3 prompts and the count 10 = the 3 prompts copied to 10, all different."
        }
        hint={
          <span className="hint">
            Comma separated, e.g. 10, 20, 50, 100, 1000. Each count runs all its repetitions before the next count, so a
            big count does not push a small one out of the cache before it is measured again.
          </span>
        }
      >
        <input
          value={counts}
          onChange={(e) => setCounts(e.target.value)}
          placeholder="10, 20, 50, 100, 1000"
          required
        />
      </Field>
      <div className="load-row full">
        <fieldset className="engine-options load-box">
          <legend>
            Each count sends
            <Info
              text={
                "Each repetition sends every prompt of the count once, so requests = count × repetitions.\nTokens: roughly how much prompt text the count puts in the cache."
              }
            />
          </legend>
          <div className="form-grid">
            <Field
              label="Concurrency"
              info={
                "Requests in flight at once, the same for every count.\n1 (default): the cleanest numbers.\nHigher: requests in flight take KV cache too, so the cache holds fewer prompts and the drop comes earlier."
              }
            >
              <NumberInput
                min={1}
                max={10000}
                value={config.cache_concurrency ?? 1}
                onChange={(v) => set("cache_concurrency", v)}
                required
              />
            </Field>
            {valid.length > 0 && (
              <div className="field full">
                <span className="field-label">Size of each count</span>
                <div className="per-level-scroll">
                  <table className="per-level-table">
                    <tbody>
                      <tr>
                        <th scope="row">Unique prompts</th>
                        {valid.map((n) => (
                          <td key={n} className="num">
                            {fmt(n, 0)}
                          </td>
                        ))}
                      </tr>
                      <tr>
                        <th scope="row">
                          ≈ Prompt tokens (rough, can be 2× off) <Info text={ROUGH_TOKENS_INFO} />
                        </th>
                        {valid.map((n) => (
                          <td key={n} className="num">
                            {promptCount ? fmt(countTokens(n), 0) : "–"}
                          </td>
                        ))}
                      </tr>
                      <tr>
                        <th scope="row">Requests</th>
                        {valid.map((n) => {
                          const total = n * config.repetitions;
                          const warning = n > BIG_LEVEL ? BIG_LEVEL_WARNING : "";
                          return (
                            <td key={n} className={"num" + (warning ? " warn-number" : "")}>
                              {fmt(total, 0)}
                              {warning && <Info warn text={warning} />}
                            </td>
                          );
                        })}
                      </tr>
                    </tbody>
                  </table>
                </div>
                <span className="hint">
                  In total {fmt(valid.reduce((sum, n) => sum + n, 0) * config.repetitions, 0)} requests at concurrency{" "}
                  {config.cache_concurrency ?? 1}.
                </span>{" "}
              </div>
            )}
          </div>
        </fieldset>
        <Field
          label="Repetitions"
          info={
            "How many times each count is sent, with the same tags:\nRepetition 1 (cold): the prompts are new, so the cache cannot help.\nRepetitions 2 and later (warm): show whether the cache still held them. The charts show cold and warm apart.\nAt least 2; 3 (default) gives 2 warm values to average."
          }
          hint={config.repetitions >= 2 ? `1 cold, ${config.repetitions - 1} warm` : undefined}
        >
          <NumberInput min={2} max={50} value={config.repetitions} onChange={(v) => set("repetitions", v)} required />
        </Field>
      </div>
    </>
  );
}

const TAGS_PER_COUNT_INFO =
  "Each count gets new tags, so no count can hit the cache with another count's prompts. Its repetitions send the same tagged prompts, so repetitions 2 and later can be found in the cache.";
function TagsPerCountHelp() {
  return (
    <ul className="tip-list">
      <li>
        <b>New tags for each count:</b> the 20-prompt step does not reuse the tags of the 10-prompt step, so nothing it
        sends is cached before it starts.
      </li>
      <li>
        <b>The same tags for its repetitions:</b> repetition 1 puts the tagged prompts in the cache; repetitions 2 and
        later send exactly the same text, so they are fast while the cache still holds them.
      </li>
      <li>
        <b>Not saved:</b> as with every tag, they are made while the run runs; Show command's Download makes them for
        one count and repetition.
      </li>
    </ul>
  );
}

// ─── Server metrics picker ──────────────────────────────────────────────────

/** Info text of "Concurrency levels to test". */
export const CONCURRENCY_INFO =
  "Requests in flight at once. Prompts go in list order; few prompts repeat, many prompts run side by side.";

const KIND_TEXT = { gauge: "level", counter: "count", histogram: "per request" };

/** Which vLLM /metrics values a suite records, and how often they are read.
 *  The important ones are shown; the rest stay folded away and off unless picked. */
export function ServerMetricsPicker({
  value,
  onChange,
  isNew,
  cacheTest = false,
}: {
  value: ServerMetricsOptions;
  onChange: (v: ServerMetricsOptions) => void;
  isNew: boolean;
  /** KV cache filling: suggest switching the metrics on (they show when the cache is full). */
  cacheTest?: boolean;
}) {
  const catalog = useLoad(() => api<ServerMetricInfo[]>("/server-metrics"), []);
  const endpoints = useLoad(() => api<Endpoint[]>("/endpoints"), [], 0, "endpoints");
  const [endpointId, setEndpointId] = useState("");
  const [metricsAgent, setMetricsAgent] = useState<number | null>(null); // the agent reads the /metrics page
  const [found, setFound] = useState<{ name: string; kind: string }[]>([]);
  const [findError, setFindError] = useState("");
  const [findNote, setFindNote] = useState("");
  const known = catalog.data ?? [];
  const defaults = known.filter((m) => m.default).map((m) => m.name);

  // A new suite starts with the important metrics switched on.
  useEffect(() => {
    if (isNew && catalog.data && value.metrics.length === 0) onChange({ ...value, metrics: defaults });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, when the metric list loads; after that the user's own picks (even none) stay
  }, [catalog.data]);

  const chosen = new Set(value.metrics);
  // With no metric picked nothing would be recorded (it showed as "not available for this endpoint"):
  // the switch goes off by itself.
  const setMetrics = (metrics: string[]) =>
    onChange({ ...value, metrics, enabled: metrics.length > 0 ? value.enabled : false });
  const toggle = (name: string, on: boolean) => {
    const next = new Set(chosen);
    if (on) next.add(name);
    else next.delete(name);
    setMetrics([...next].sort());
  };
  // Metrics outside the catalogue: found on an endpoint, or already chosen earlier.
  const knownNames = new Set(known.map((m) => m.name));
  const extraNames = [...new Set([...found.map((f) => f.name), ...value.metrics])]
    .filter((n) => !knownNames.has(n))
    .sort();
  const others = known.filter((m) => !m.default);
  const otherChosen = others.filter((m) => chosen.has(m.name)).length + extraNames.filter((n) => chosen.has(n)).length;

  async function findOnEndpoint() {
    setFindError("");
    setFindNote("");
    try {
      const from = metricsAgent === null ? "" : `?agent_id=${metricsAgent}`;
      const list = await api<{ name: string; kind: string }[]>(`/endpoints/${endpointId}/server-metrics${from}`);
      setFound(list);
      const extra = list.filter((m) => !knownNames.has(m.name)).length;
      if (list.length === 0) setFindError("That endpoint's /metrics page has no server metrics.");
      else
        setFindNote(
          extra
            ? `Found ${list.length} metrics; ${extra} not in the lists above were added at the end.`
            : `Found ${list.length} metrics; all of them are already in the lists above.`,
        );
    } catch (e) {
      setFindError((e as Error).message);
    }
  }

  const box = (m: { name: string; label?: string; explain?: string; kind?: string }) => (
    <label key={m.name} className="check metric-check">
      <input type="checkbox" checked={chosen.has(m.name)} onChange={(e) => toggle(m.name, e.target.checked)} />
      <span>
        {m.label ?? <span className="mono">{m.name}</span>}
        {m.explain && <Info text={`${m.explain} (${m.name})`} />}
        {m.kind && <span className="muted small"> · {KIND_TEXT[m.kind as keyof typeof KIND_TEXT] ?? m.kind}</span>}
      </span>
    </label>
  );

  return (
    <fieldset className="engine-options">
      <legend>
        vLLM server metrics
        <Info
          text={
            "Numbers the server reports about itself (requests in progress, memory use, where time goes), read before, during and after each stage."
          }
        />
      </legend>
      <div className="form-grid">
        {cacheTest && !value.enabled && (
          <span className="hint warn-text full">
            If you are using vLLM, turning this on is highly recommended: it shows when the cache is full.
          </span>
        )}
        {/* Two columns wide, so the label stays on one line next to "Read /metrics every". */}
        <label className="check span-2">
          <input
            type="checkbox"
            checked={value.enabled}
            onChange={(e) =>
              onChange({
                ...value,
                enabled: e.target.checked,
                // Switched on with nothing picked: start from the recommended metrics again.
                metrics: e.target.checked && value.metrics.length === 0 ? defaults : value.metrics,
              })
            }
          />{" "}
          Record server metrics during the run
        </label>
        {value.enabled && (
          <Field
            label="Read /metrics every (seconds)"
            info={
              "How often the app reads the server's /metrics page while a stage runs.\nShorter: a more detailed timeline that catches short peaks, but more requests to the server.\n1 second: suits most tests.\n5-10 seconds: for long runs."
            }
          >
            <NumberInput
              step="any"
              min={0.2}
              max={60}
              value={value.interval_s}
              onChange={(v) => onChange({ ...value, interval_s: v })}
              required
            />
          </Field>
        )}
      </div>
      {value.enabled && (
        <div className="stack gap-8 mt-10">
          <div className="row small justify-between">
            <b>
              Default metrics (recommended)
              <Info text="The metrics most useful for judging server performance. They are switched on for every new suite." />{" "}
              · {known.filter((m) => m.default && chosen.has(m.name)).length} of {defaults.length} on
            </b>
            <span className="row">
              <Button variant="link" type="button" onClick={() => setMetrics(defaults)}>
                Reset to defaults
              </Button>
              <Button variant="link" type="button" onClick={() => setMetrics([])}>
                None
              </Button>
            </span>
          </div>
          <div className="metric-grid">{known.filter((m) => m.default).map(box)}</div>
          <details className="advanced">
            <summary>More metrics ({otherChosen} on)</summary>
            <div className="metric-grid mt-8">
              {others.map(box)}
              {extraNames.map((name) => box({ name, kind: found.find((f) => f.name === name)?.kind }))}
            </div>
            <div className="row small mt-10">
              <span className="muted">Other metrics an endpoint offers:</span>
              <SearchSelect
                compact
                ariaLabel="Endpoint to read metrics from"
                placeholder="Choose endpoint…"
                value={endpointId === "" ? null : Number(endpointId)}
                onChange={(id: number) => setEndpointId(String(id))}
                options={(endpoints.data ?? []).map((e) => ({ value: e.id, label: e.name }))}
              />
              <span className="muted">from</span>
              <AgentSelect
                value={metricsAgent}
                onChange={setMetricsAgent}
                ariaLabel="Agent that reads the metrics"
                compact
                required={false}
              />
              <Button
                variant="outline"
                type="button"
                disabled={!endpointId || metricsAgent === null}
                onClick={findOnEndpoint}
              >
                Find metrics
              </Button>
            </div>
            <ErrorBox error={findError} />
            {findNote && <div className="muted small mt-6">{findNote}</div>}
          </details>
        </div>
      )}
    </fieldset>
  );
}

// ─── Load descriptions and the command window ───────────────────────────────

/** What one level sends, e.g. "each prompt once (4 requests)" or "20 requests" or "30s". */
export function describePerLevel(c: SuiteConfig): string {
  if (isCacheTest(c)) return `each count of unique prompts once, at concurrency ${c.cache_concurrency ?? 1}`;
  if (c.load_mode === "duration") return `${c.duration_seconds}s`;
  if (c.load_mode === "prompts")
    return `each prompt once (${promptCount(c)} request${promptCount(c) === 1 ? "" : "s"})`;
  if (c.load_mode === "per_stream") return `each prompt × concurrency (${promptCount(c)} × level)`;
  if (c.requests_factor != null)
    return `${c.requests_factor} × concurrency requests (at least ${c.requests_min ?? "the prompt count"})`;
  return `${c.requests_per_level} requests`;
}

/** Short text like "20 requests × 4 levels × 3 repetitions". */
export function describeLoad(c: SuiteConfig): string {
  if (isCacheTest(c)) {
    const counts = c.cache_counts?.length ?? 0;
    // The type itself is in its own column / field, not in this text.
    return `${counts} count${counts === 1 ? "" : "s"} × ${c.repetitions} repetitions (1 cold, ${c.repetitions - 1} warm) at concurrency ${c.cache_concurrency ?? 1}`;
  }
  const levels = c.concurrency_levels.length;
  return `${describePerLevel(c)} × ${levels} level${levels === 1 ? "" : "s"} × ${c.repetitions} repetition${c.repetitions === 1 ? "" : "s"}`;
}

/** Window with the exact engine command and files for the suite settings in the form. */
function CommandWindow({ config, onClose }: { config: () => SuiteConfig | string; onClose: () => void }) {
  const endpoints = useLoad(() => api<Endpoint[]>("/endpoints"), [], 0, "endpoints");
  const built = config();
  const levels = typeof built === "string" ? [] : levelsOf(built);
  const cacheTest = typeof built !== "string" && isCacheTest(built);
  const [endpointId, setEndpointId] = useState("");
  const [concurrency, setConcurrency] = useState(levels[0] ?? 1);
  const [repetition, setRepetition] = useState(1); // which repetition's prompts.jsonl the preview shows
  const preview = useLoad(async () => {
    if (typeof built === "string") throw new Error(built);
    return api<Reproduce>("/suites/command-preview", "POST", {
      config: built,
      endpoint_id: endpointId ? Number(endpointId) : null,
      concurrency,
      repetition,
    });
  }, [endpointId, concurrency, repetition]);
  const data = preview.data;
  // Everything in one text, for the single "Copy all" click. prompts.jsonl is not in it (it can
  // be huge): it comes from its Download button.
  const all = data
    ? [
        "# " + data.note,
        data.system_prompt && "# System prompt: " + data.system_prompt,
        data.install,
        ...Object.entries(data.files).map(([name, content]) =>
          name === "prompts.jsonl"
            ? `\n# ---- ${name} ----\n# Save it here with the Download button next to prompts.jsonl in the app.`
            : `\n# ---- ${name} ----\ncat > ${name} <<'EOF'\n${content}\nEOF`,
        ),
        "\n# ---- run ----",
        data.command,
      ]
        .filter(Boolean)
        .join("\n")
    : "";

  return (
    <Modal
      title="Command for these settings"
      onClose={onClose}
      wide
      actions={data && <CopyButton text={all} label="Copy all" variant="default" />}
    >
      <div className="stack gap-10">
        <div className="muted small">
          The exact engine command and files these settings produce, to run the same test without the app. It follows
          the form as it is now, even before you save. The app also reads the server's /metrics and sends its warm-up
          requests itself; those are not part of the command.
        </div>
        <div className="form-grid">
          <Field
            label="Endpoint"
            info="Fills in the server address, model and API key. Placeholders such as YOUR_SERVER are used when none is chosen. A real API key is never shown."
          >
            <SearchSelect
              ariaLabel="Endpoint"
              value={endpointId === "" ? 0 : Number(endpointId)}
              onChange={(id: number) => setEndpointId(id ? String(id) : "")}
              options={[
                { value: 0, label: "Placeholders (YOUR_SERVER, YOUR_MODEL)" },
                ...(endpoints.data ?? []).map((e) => ({ value: e.id, label: e.name })),
              ]}
            />
          </Field>
          <Field
            label={cacheTest ? "Unique prompts" : "Concurrency level"}
            info={
              cacheTest
                ? "Each count of unique prompts runs the same command with its own prompt file. Pick which one to show."
                : "Each level of the suite runs the same command with its own concurrency. Pick which one to show."
            }
          >
            <SearchSelect
              ariaLabel={cacheTest ? "Unique prompts" : "Concurrency level"}
              value={concurrency}
              onChange={(v: number) => setConcurrency(v)}
              options={levels.map((c) => ({
                value: c,
                label: cacheTest ? `${fmt(c, 0)} unique prompts` : `${c} concurrent request${c === 1 ? "" : "s"}`,
              }))}
            />
          </Field>
        </div>
        <ErrorBox error={preview.error} />
        {data && (
          <>
            <div className="muted small">{data.note}</div>
            {data.system_prompt && (
              <div className="small">
                <b>System prompt:</b> {data.system_prompt}
              </div>
            )}
            {[["Install", data.install], ["Command", data.command], ...Object.entries(data.files)].map(
              ([title, text]) =>
                text &&
                // prompts.jsonl: a preview and a Download of one level and repetition, no Copy.
                (title === "prompts.jsonl" && typeof built !== "string" ? (
                  // The level is the one chosen at the top; only the Repetition ID is picked here.
                  <PromptFileBlock
                    key={title}
                    preview={text}
                    levels={levels}
                    repetitions={built.repetitions}
                    level={concurrency}
                    repetition={repetition}
                    onRepetition={setRepetition}
                    levelLabel={cacheTest ? "Unique prompts" : "Level"}
                    pictures={data.pictures}
                    onDownload={(level, repetition) =>
                      downloadFile(
                        "/suites/command-file",
                        cacheTest
                          ? `prompts-${level}-unique-repetition-${repetition}.jsonl`
                          : `prompts-level-${level}-repetition-${repetition}.jsonl`,
                        "POST",
                        { config: built, concurrency: level, repetition },
                      )
                    }
                  />
                ) : (
                  <div key={title}>
                    <div className="row small justify-between">
                      <b>{title}</b>
                      <CopyButton text={text} variant="link" />
                    </div>
                    <CommandText text={text} />
                  </div>
                )),
            )}
          </>
        )}
      </div>
    </Modal>
  );
}

// ─── Suite form: shared pieces and calculations ──────────────────────────────

/** What the parts of the suite form get: the config, and how to change one field or several. */
type ConfigPart = {
  config: SuiteConfig;
  set: (key: keyof SuiteConfig, value: unknown) => void;
  update: (changes: Partial<SuiteConfig>) => void;
};

/** A required number field of the config (0 or more). */
function ConfigNumber({
  config,
  set,
  field,
  step = 1,
}: Omit<ConfigPart, "update"> & {
  field: keyof SuiteConfig;
  step?: number;
}) {
  return <NumberInput step={step} min={0} value={config[field] as number} onChange={(v) => set(field, v)} required />;
}

/**
 * The config the form opens with. A new suite starts from Settings -> Suite defaults, and avoids
 * prefix-cache hits and shuffles the prompt order unless those defaults say otherwise. Older suites
 * may miss newer fields: those come from the built-in defaults.
 */
function startingConfig(suite: Pick<Suite, "config"> | null, startDefaults?: SuiteStartDefaults): SuiteConfig {
  const defaults = concurrencyDefaults(startDefaults);
  const base: SuiteConfig = {
    ...DEFAULTS,
    ...(suite ? {} : { unique_prompts: true, tags_per_level: true, random_order: true, ...defaults }),
    vllm: { ...DEFAULTS.vllm, ...(suite ? {} : defaults?.vllm) },
  };
  return {
    ...base,
    ...suite?.config,
    vllm: { ...base.vllm, ...suite?.config.vllm },
    // Saved suites without a multiplier keep their typed number (Custom), not the new x 2.
    ...(suite ? { requests_factor: suite.config.requests_factor ?? null } : {}),
  };
}

/** " · 15 pictures" for a set with pictures, "" without. */
const picturesText = (promptSet: PromptSet) =>
  promptSet.pictures ? ` · ${fmt(promptSet.pictures, 0)} picture${promptSet.pictures === 1 ? "" : "s"}` : "";

/** The ticked prompt sets that have pictures on their prompts. */
function pickedSetsWithPictures(config: SuiteConfig, promptSets?: PromptSet[] | null): PromptSet[] {
  if (config.prompt_source !== "saved") return [];
  return (config.prompt_set_ids ?? []).flatMap((id) => {
    const promptSet = promptSets?.find((candidate) => candidate.id === id);
    return promptSet?.pictures ? [promptSet] : [];
  });
}

/** "10, 100 1000" -> ["10", "100", "1000"]. */
const splitList = (text: string) => text.split(/[,\s]+/).filter(Boolean);

/** Ticked prompt sets: one entry per prompt, made by `entry` from the set (the server fills in the texts). */
function perSetPrompt<T>(config: SuiteConfig, promptSets: PromptSet[] | null, entry: (set: PromptSet) => T): T[] {
  return (config.prompt_set_ids ?? []).flatMap((id) => {
    const promptSet = promptSets?.find((candidate) => candidate.id === id);
    return promptSet ? Array<T>(promptSet.count).fill(entry(promptSet)) : [];
  });
}

/** Requests one level sends; null for a fixed time (that depends on the server's speed). */
function requestsForLevel(config: SuiteConfig, level: number, promptCount: number, minRequests: number): number | null {
  if (config.load_mode === "prompts") return promptCount;
  if (config.load_mode === "per_stream") return promptCount * level;
  if (config.load_mode !== "requests") return null;
  // A concurrency multiplier: factor x the level, at least Min, at most 100,000 (as engines.requests_for_level).
  if (config.requests_factor == null) return config.requests_per_level;
  return Math.min(100000, Math.max(minRequests, 1, Math.round(config.requests_factor * level)));
}

// ─── Suite form ──────────────────────────────────────────────────────────────

/** The note shown when ticked prompt sets have pictures. */
function PicturesNote({ config, sets }: { config: SuiteConfig; sets: PromptSet[] }) {
  const names = sets.map((promptSet) => promptSet.name).join(", ");
  if (config.api_mode !== "chat")
    return (
      <div className="alert mt-8" role="alert">
        {names}: these prompts have pictures, which only Chat completions can send. Choose Chat completions under
        Advanced settings, or prompt sets without pictures.
      </div>
    );
  const tagged = !!config.unique_prompts || isCacheTest(config);
  return (
    <div className="alert warn mt-8">
      {names}: these prompts have pictures. The endpoint needs a model that reads pictures (a vision model).{" "}
      {tagged
        ? "Avoid prefix-cache hits also gives every request its own copy of each picture."
        : "The same picture files are sent every time."}
      <Info text={PICTURE_COPIES_INFO} />
    </div>
  );
}

/** A suite the AI assistant proposed, opened in the suite window ("Open in form"). */
/** Starting values of the suite window: an AI proposal, or a clone (`cloned`: a whole suite's settings). */
type SuiteDraft = {
  name: string;
  description: string;
  config: SuiteConfig;
  suite_id?: number | null;
  cloned?: boolean;
};

function SuiteForm({
  suite,
  defaults,
  draft,
  onClose,
  onSaved,
  onClone,
}: {
  suite: Suite | null;
  defaults?: SuiteStartDefaults;
  draft?: SuiteDraft;
  onClose: () => void;
  onSaved: () => void;
  /** Testers and up: Clone on a revision, with the address of its draft. */
  onClone?: (draftPath: string) => void;
}) {
  const plain = draft?.cloned
    ? startingConfig(draft)
    : draft
      ? startingConfig(suite ? { ...suite, config: draft.config } : null, draft.config)
      : startingConfig(suite, defaults);
  // A new suite starts in the load type of Settings -> Suite defaults (an AI draft keeps its own).
  const startsAsCache = !suite && !draft && defaults?.load_type === "kv_cache";
  const start: SuiteConfig = startsAsCache
    ? { ...plain, ...cacheStart(plain, defaults?.kv_cache), load_type: "kv_cache" }
    : plain;
  const engines = useLoad(() => api<EngineInfo[]>("/engines"), []);
  const promptSets = useLoad(() => api<PromptSet[]>("/prompt-sets"), [], 0, "prompt-sets");
  const systemPrompts = useLoad(() => api<SystemPrompt[]>("/system-prompts"), []);
  const locked = !!suite?.locked;
  const [name, setName] = useState(draft?.name ?? suite?.name ?? "");
  const [description, setDescription] = useState(draft?.description ?? suite?.description ?? "");
  const [config, setConfig] = useState(start);
  // Edited as text and parsed when saving.
  const [prompts, setPrompts] = useState(start.prompt_source === "saved" ? "" : start.prompts.join("\n"));
  const [levels, setLevels] = useState(start.concurrency_levels.join(", "));
  const [counts, setCounts] = useState((start.cache_counts ?? DEFAULTS.cache_counts!).join(", "));
  const [extra, setExtra] = useState(JSON.stringify(start.extra_body, null, 2));
  const [showCommand, setShowCommand] = useState(false);
  // Load type: the other type's values of the shared fields (output tokens, warm-up, order,
  // repetitions), so switching back gives them again. null = not switched yet in this window.
  const [otherType, setOtherType] = useState<Partial<SuiteConfig> | null>(startsAsCache ? sharedValues(plain) : null);
  const action = useAction();

  const update = (changes: Partial<SuiteConfig>) => setConfig({ ...config, ...changes });
  const set = (key: keyof SuiteConfig, value: unknown) => update({ [key]: value });
  const part: ConfigPart = { config, set, update };
  const cacheTest = isCacheTest(config);
  useAiForm({
    kind: "suite",
    title: locked ? "Built-in suite window (read-only)" : suite ? `Edit suite #${suite.id}` : "New suite window",
    values: { name, description, config, prompts_text: prompts.slice(0, 2000), levels, cache_counts: counts },
  });

  function changeType(next: "concurrency" | "kv_cache") {
    if (next === (config.load_type ?? "concurrency")) return;
    const mine = sharedValues(config);
    const cacheDefaults = suite ? undefined : defaults?.kv_cache;
    const theirs = otherType ?? (next === "kv_cache" ? cacheStart(config, cacheDefaults) : {});
    if (!otherType && next === "kv_cache" && cacheDefaults?.cache_counts)
      setCounts(cacheDefaults.cache_counts.join(", "));
    setOtherType(mine);
    update({ ...theirs, load_type: next });
  }

  const levelList = splitList(levels);
  const countList = splitList(counts);
  const promptList =
    config.prompt_source === "saved"
      ? perSetPrompt(config, promptSets.data, (promptSet) => promptSet.preview)
      : prompts
          .split("\n")
          .map((prompt) => prompt.trim())
          .filter(Boolean);
  // KV cache filling: characters of each prompt (a ticked set: its average), to estimate the
  // tokens one count puts in the cache. The copies go round the list, like the run does.
  const promptChars =
    config.prompt_source === "saved"
      ? perSetPrompt(config, promptSets.data, (promptSet) => promptSet.characters / Math.max(1, promptSet.count))
      : promptList.map((prompt) => prompt.length);
  const allChars = promptChars.reduce((sum, chars) => sum + chars, 0);
  const countTokens = (count: number) => {
    if (promptChars.length === 0) return 0;
    const rounds = Math.floor(count / promptChars.length);
    const rest = promptChars.slice(0, count % promptChars.length).reduce((sum, chars) => sum + chars, 0);
    return approxTokens(rounds * allChars + rest);
  };

  /** The config as it would be saved, or an error message. */
  function buildConfig(): SuiteConfig | string {
    let extraBody: Record<string, unknown>;
    try {
      extraBody = JSON.parse(extra || "{}");
    } catch {
      return 'Extra request fields must be valid JSON, for example {"top_p": 0.9}';
    }
    return {
      ...config,
      prompts: promptList,
      concurrency_levels: levelList.map(Number),
      cache_counts: countList.map(Number),
      extra_body: extraBody,
    };
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(async () => {
      const built = buildConfig();
      if (typeof built === "string") throw new Error(built);
      await api(suite ? `/suites/${suite.id}` : "/suites", suite ? "PUT" : "POST", {
        name,
        description,
        config: built,
      });
    });
    if (ok) onSaved();
  }

  return (
    <Modal
      title={locked ? "Built-in test suite" : suite ? "Edit test suite" : "New test suite"}
      onClose={onClose}
      actions={
        <>
          <AskAiButton />
          <Button
            variant="outline"
            type="button"
            onClick={() => setShowCommand(true)}
            title="The exact engine command and files these settings give, to run the test without the app"
          >
            Show command
          </Button>
          {suite && <RevisionsButton path={`/suites/${suite.id}`} title={suite.name} onClone={onClone} />}
        </>
      }
    >
      {showCommand && <CommandWindow config={buildConfig} onClose={() => setShowCommand(false)} />}
      <form onSubmit={submit} className="stack">
        <ErrorBox error={action.error} />
        {locked && (
          <div className="alert info">
            A built-in suite. It can be used in runs as it is but not changed; use <b>Clone</b> on the list to get a
            copy you can edit.
          </div>
        )}
        {/* A built-in suite: every field is shown but cannot be changed. */}
        <fieldset disabled={locked} className="plain-fieldset stack">
          <div className="form-grid">
            <Field label="Name" hint={<CharCount value={name} max={NAME_MAX} />}>
              <input value={name} onChange={(e) => setName(e.target.value)} maxLength={NAME_MAX} required autoFocus />
            </Field>
            <Field label="Description" hint={<CharCount value={description} max={TEXT_MAX} />}>
              <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={TEXT_MAX} />
            </Field>
            <Field
              label="Benchmark engine"
              full
              info={
                "The tool that sends the requests and measures them:\nGuideLLM: from the vLLM project.\nNVIDIA AIPerf: from NVIDIA.\nResults are shown the same way whichever you pick."
              }
            >
              <SearchSelect
                ariaLabel="Benchmark engine"
                value={config.engine}
                onChange={(v: string) => set("engine", v)}
                options={
                  engines.data
                    ? engines.data.map((e) => ({ value: e.id, label: `${e.label} v${e.version}` }))
                    : [{ value: config.engine, label: ENGINE_LABELS[config.engine] }]
                }
              />
            </Field>
          </div>

          <h3 className="section">1. Prompts to send</h3>
          <PromptsPart
            {...part}
            prompts={prompts}
            setPrompts={setPrompts}
            promptSets={promptSets.data ?? undefined}
            systemPrompts={systemPrompts.data ?? undefined}
          />

          <h3 className="section">2. How much load</h3>
          <div className="form-grid">
            <Field
              label={
                <>
                  Load type
                  <Info text={LOAD_TYPE_INFO} content={<LoadTypeHelp />} wide />
                </>
              }
              full
            >
              <SearchSelect
                ariaLabel="Load type"
                value={config.load_type ?? "concurrency"}
                onChange={(v: "concurrency" | "kv_cache") => changeType(v)}
                options={LOAD_TYPE_OPTIONS}
              />
            </Field>
            {cacheTest ? (
              <CacheFillingOptions
                config={config}
                set={set}
                counts={counts}
                setCounts={setCounts}
                countList={countList}
                countTokens={countTokens}
                promptCount={promptList.length}
              />
            ) : (
              <ConcurrencyOptions {...part} levels={levels} setLevels={setLevels} promptCount={promptList.length} />
            )}
          </div>

          <ServerMetricsPicker
            value={config.vllm}
            onChange={(v) => set("vllm", v)}
            isNew={!suite && !defaults}
            cacheTest={cacheTest}
          />

          {/* Engine-only options, folded like Advanced settings, under the server metrics. */}
          {config.engine === "guidellm" && <GuideLLMOptions {...part} />}
          {config.engine === "aiperf" && <AIPerfOptions {...part} />}
          <AdvancedSettings {...part} extra={extra} setExtra={setExtra} />
          <SuiteSummary config={config} levelList={levelList} countList={countList} />
        </fieldset>
        <div className="modal-foot mt-0">
          <Button variant="outline" type="button" onClick={onClose}>
            {locked ? "Close" : "Cancel"}
          </Button>
          {!locked && <Button>Save</Button>}
        </div>
      </form>
    </Modal>
  );
}

// ─── Suite form, part 1: prompts ─────────────────────────────────────────────

/** "1. Prompts to send": system prompt, prompt sets or custom prompts, max output tokens, temperature. */
function PromptsPart({
  config,
  set,
  update,
  prompts,
  setPrompts,
  promptSets,
  systemPrompts,
}: ConfigPart & {
  prompts: string;
  setPrompts: (text: string) => void;
  promptSets?: PromptSet[];
  systemPrompts?: SystemPrompt[];
}) {
  const setOption = (promptSet: PromptSet) => {
    const tokens = fmt(approxTokens(promptSet.characters), 0);
    const description = promptSet.description ? " · " + promptSet.description.slice(0, 200) : "";
    return {
      value: promptSet.id,
      label: `${promptSet.locked ? "🔒 " : ""}#${promptSet.id} ${promptSet.name}`,
      icon: <PromptSetKindIcon pictures={promptSet.pictures} />,
      search: setKindText(promptSet.pictures),
      detail: `${promptSet.count} prompt${promptSet.count === 1 ? "" : "s"}${picturesText(promptSet)} · approx ${tokens} tokens${description}`,
    };
  };
  const withPictures = pickedSetsWithPictures(config, promptSets);
  return (
    <div className="form-grid">
      <SystemPromptChoice config={config} set={set} update={update} systemPrompts={systemPrompts} />
      <div className="field full">
        <span className="field-label">
          Prompts
          <Info
            text={
              "The questions sent to the model. Requests go through the list in order and start again at the top.\nPrompt sets: come from the Prompt sets tab and can be shared by several suites.\nCustom: typed here, one per line; they belong to this suite only."
            }
          />
        </span>
        <div className="row gap-18 mb-6">
          <label className="check">
            <input
              type="radio"
              name="prompt_source"
              checked={config.prompt_source === "saved"}
              onChange={() => set("prompt_source", "saved")}
            />{" "}
            Prompt sets
          </label>
          <label className="check">
            <input
              type="radio"
              name="prompt_source"
              checked={config.prompt_source !== "saved"}
              onChange={() => set("prompt_source", "custom")}
            />{" "}
            Custom
          </label>
        </div>
        {config.prompt_source === "saved" ? (
          <>
            {promptSets?.length === 0 ? (
              <div className="muted small">
                No prompt sets yet. Add them on the Prompt sets tab of the Test suites page.
              </div>
            ) : (
              <SearchSelect
                multi
                ariaLabel="Prompt sets"
                newestFirst
                placeholder="Search or pick prompt sets…"
                noOptions="No prompt set matches"
                value={config.prompt_set_ids ?? []}
                onChange={(ids: number[]) => set("prompt_set_ids", ids)}
                options={newestFirst(promptSets).map(setOption)}
              />
            )}
            <span className="hint">
              Pick one or more sets; type to search by name, #ID or description. All their prompts are sent, set by set,
              in the order you pick them (left to right). Editing a set later changes it in every suite that uses it.
            </span>
            {withPictures.length > 0 && <PicturesNote config={config} sets={withPictures} />}
          </>
        ) : (
          <>
            <textarea
              value={prompts}
              onChange={(e) => setPrompts(e.target.value)}
              rows={4}
              required
              placeholder={"Prompt #1\nPrompt #2"}
              aria-label="Custom prompts"
            />
            <span className="hint">One prompt per line.</span>
          </>
        )}
      </div>
      <Field
        label="Max output tokens"
        info="The longest answer the model may write, in tokens (a token is about ¾ of a word). Every request stops here at the latest. Bigger = longer requests."
      >
        <ConfigNumber config={config} set={set} field="max_tokens" />
      </Field>
      <Field
        label="Temperature"
        info="How random the answers are. 0 = always the same answer for the same prompt, which gives the most repeatable benchmark."
      >
        <ConfigNumber config={config} set={set} field="temperature" step={0.1} />
      </Field>
    </div>
  );
}

const SYSTEM_PROMPT_HINTS = {
  none: "",
  saved: "Editing it later on the System prompts tab changes it in every suite that uses it.",
  custom: "Typed here, for this suite only.",
};

const SYSTEM_PROMPT_CHOICES = [
  { value: "none", label: "None" },
  { value: "saved", label: "Saved" },
  { value: "custom", label: "Custom" },
] as const;

/** System prompt of "1. Prompts to send": none, one from the System prompts tab, or typed here.
 *  Completions requests have no system message, so the choice is greyed out for them. */
function SystemPromptChoice({ config, set, update, systemPrompts }: ConfigPart & { systemPrompts?: SystemPrompt[] }) {
  const source = config.system_prompt_source ?? "none";
  const chat = config.api_mode === "chat";
  const option = (systemPrompt: SystemPrompt) => ({
    value: systemPrompt.id,
    label: `${systemPrompt.locked ? "🔒 " : ""}#${systemPrompt.id} ${systemPrompt.name}`,
    detail: `approx ${fmt(approxTokens(systemPrompt.characters), 0)} tokens · ${systemPrompt.preview.slice(0, 200)}`,
  });
  const choices = (
    <div className="row gap-18 mb-6">
      {SYSTEM_PROMPT_CHOICES.map((choice) => (
        <label key={choice.value} className="check">
          <input
            type="radio"
            name="system_prompt_source"
            checked={source === choice.value}
            disabled={!chat}
            onChange={() => update({ system_prompt_source: choice.value })}
          />{" "}
          {choice.label}
        </label>
      ))}
    </div>
  );
  return (
    <div className="field full">
      <span className="field-label">
        System prompt <span className="muted ml-1">(optional)</span>
        <Info text={SYSTEM_PROMPT_INFO} />
      </span>
      {chat ? (
        choices
      ) : (
        <HoverTip
          text="This suite sends completions requests, which have no system message. Choose Chat requests to use a system prompt."
          className="inline-flex"
        >
          {choices}
        </HoverTip>
      )}
      {chat && source === "saved" && (
        <>
          {systemPrompts?.length === 0 ? (
            <div className="muted small">No system prompts yet. Add them on the System prompts tab of this page.</div>
          ) : (
            <SearchSelect
              ariaLabel="System prompt"
              newestFirst
              placeholder="Search or pick a system prompt…"
              noOptions="No system prompt matches"
              value={config.system_prompt_id ?? null}
              onChange={(id) => set("system_prompt_id", id)}
              options={newestFirst(systemPrompts).map(option)}
            />
          )}
        </>
      )}
      {chat && source === "custom" && (
        <textarea
          value={config.system_prompt}
          onChange={(e) => set("system_prompt", e.target.value)}
          rows={3}
          required
          maxLength={PROMPT_MAX}
          aria-label="Custom system prompt"
        />
      )}
      {chat && source !== "none" && <span className="hint">{SYSTEM_PROMPT_HINTS[source]}</span>}
    </div>
  );
}

// ─── Suite form, part 2: load (concurrency) ──────────────────────────────────

/** Concurrency load type: tags, order, levels, what each level sends, repetitions. */
function ConcurrencyOptions({
  config,
  set,
  update,
  levels,
  setLevels,
  promptCount,
}: ConfigPart & { levels: string; setLevels: (text: string) => void; promptCount: number }) {
  const levelList = splitList(levels);
  // "Each prompt once" sends every prompt one time, so a level can never have more in flight.
  const levelAbovePrompts =
    config.load_mode === "prompts" && promptCount > 0 && levelList.some((level) => Number(level) > promptCount);
  return (
    <>
      <UniquePromptsSwitch
        checked={!!config.unique_prompts}
        onChange={(v) => set("unique_prompts", v)}
        perLevel={!!config.tags_per_level}
        onPerLevel={(v) => set("tags_per_level", v)}
      />
      <RandomOrderSwitch checked={!!config.random_order} onChange={(v) => set("random_order", v)} />
      <Field
        label="Concurrency levels to test"
        full
        info={CONCURRENCY_INFO}
        hint={
          <>
            <span className="hint">Comma separated, e.g. 10, 100, 1000. Each one is tested on its own.</span>
            {levelAbovePrompts && (
              <span className="hint warn-text">
                At most {promptCount} at once ({promptCount} prompt
                {promptCount === 1 ? "" : "s"}). You might prefer "A fixed number of requests" instead.
              </span>
            )}
          </>
        }
      >
        <input value={levels} onChange={(e) => setLevels(e.target.value)} placeholder="1, 2, 4, 8, 16" required />
      </Field>
      {/* "Each level sends" in its own box; Repetitions stays on its right whatever is chosen. */}
      <div className="load-row full">
        <LevelLoadBox config={config} set={set} update={update} levelList={levelList} promptCount={promptCount} />
        <Field
          label="Repetitions (to average)"
          info="How many times the whole test is repeated. The app shows the average and how much the repetitions differ (± std). 3 or more makes the result trustworthy."
        >
          <ConfigNumber config={config} set={set} field="repetitions" />
        </Field>
      </div>
    </>
  );
}

/** "Each level sends": the load mode with its own options and the requests per level. */
function LevelLoadBox({
  config,
  set,
  update,
  levelList,
  promptCount,
}: ConfigPart & { levelList: string[]; promptCount: number }) {
  // Min of the concurrency multiplier: the number of prompts until the user types another.
  const minRequests = config.requests_min ?? Math.max(1, promptCount);
  const plural = promptCount === 1 ? "" : "s";
  return (
    <fieldset className="engine-options load-box">
      <legend>
        Each level sends
        <Info text={LOAD_MODE_INFO} content={<LoadModeHelp />} wide />
      </legend>
      <div className="form-grid">
        <div className="field full">
          <SearchSelect
            ariaLabel="Each level sends"
            value={config.load_mode}
            onChange={(mode: SuiteConfig["load_mode"]) =>
              // A fixed number starts as the multiplier: 2 x the highest level.
              update({ load_mode: mode, ...(mode === "requests" ? { requests_factor: 2 } : {}) })
            }
            options={[
              { value: "duration", label: "For a fixed time" },
              { value: "prompts", label: `Each prompt once (${promptCount} request${plural})` },
              { value: "requests", label: "A fixed number of requests" },
              { value: "per_stream", label: `Each prompt × concurrency (${promptCount} × level requests)` },
            ]}
          />
        </div>
        {config.load_mode === "requests" && <RequestsPerLevel config={config} set={set} minRequests={minRequests} />}
        {config.load_mode === "duration" && (
          <>
            <MinutesPerLevel config={config} set={set} />
            <DurationEnd config={config} set={set} />
            {config.unique_prompts && <TagsPerStreamSecond config={config} set={set} levelList={levelList} />}
          </>
        )}
        {levelList.some((level) => Number(level) > 0) && (
          <TotalPerLevel config={config} levelList={levelList} promptCount={promptCount} minRequests={minRequests} />
        )}
      </div>
    </fieldset>
  );
}

/** "A fixed number of requests": a multiplier of the concurrency (default x 2, at least Min) or a typed number. */
function RequestsPerLevel({ config, set, minRequests }: Omit<ConfigPart, "update"> & { minRequests: number }) {
  const factorMode = config.requests_factor != null;
  const customTooBig = !factorMode && config.requests_per_level > BIG_LEVEL;
  return (
    <div className="field full">
      <span className="field-label">
        Requests per level
        {customTooBig && <Info warn text={BIG_LEVEL_WARNING} />}
      </span>
      <div className="requests-choice">
        <label className="check">
          <input type="radio" name="requests_kind" checked={factorMode} onChange={() => set("requests_factor", 2)} />{" "}
          Concurrency multiplier
        </label>
        <span className={"row" + (factorMode ? "" : " is-off")} style={{ gap: 8 }}>
          ×
          <NumberInput
            step={0.1}
            min={0.1}
            value={config.requests_factor ?? 2}
            disabled={!factorMode}
            onChange={(v) => set("requests_factor", v)}
            required={factorMode}
            title="Each level sends this × its concurrency, e.g. × 2 at 500 concurrent = 1,000 requests"
          />
          <span className="hint">Min</span>
          <NumberInput
            min={1}
            max={100000}
            value={minRequests}
            disabled={!factorMode}
            onChange={(v) => set("requests_min", v)}
            required={factorMode}
            title="The multiplier never gives fewer requests per level than this"
          />
        </span>
        <label className="check">
          <input
            type="radio"
            name="requests_kind"
            checked={!factorMode}
            onChange={() => set("requests_factor", null)}
          />{" "}
          Custom
        </label>
        <span className={"row" + (!factorMode ? "" : " is-off") + (customTooBig ? " warn-value" : "")}>
          <NumberInput
            min={1}
            max={100000}
            value={config.requests_per_level}
            disabled={factorMode}
            onChange={(v) => set("requests_per_level", v)}
            required={!factorMode}
          />
        </span>
      </div>
    </div>
  );
}

/** A fixed time, when the time is up: AIPerf can let running requests finish or cancel them; GuideLLM always cancels. */
function DurationEnd({ config, set }: Omit<ConfigPart, "update">) {
  const guidellm = config.engine === "guidellm";
  const end = guidellm ? "cancel" : (config.duration_end ?? "finish");
  return (
    <Field
      label="When the time is up"
      className={guidellm ? "is-off" : undefined}
      info={
        "Requests still running when the level's time is up:\nLet them finish: the level ends a little later.\nCancel them: the level ends on time; cut requests are left out, not counted as errors.\nGuideLLM always cancels."
      }
      hint={guidellm ? "GuideLLM always cancels running requests when the time is up." : undefined}
    >
      <SearchSelect
        ariaLabel="When the time is up"
        value={end}
        disabled={guidellm}
        onChange={(v: string) => set("duration_end", v)}
        options={[
          { value: "finish", label: "Let running requests finish" },
          { value: "cancel", label: "Cancel running requests" },
        ]}
      />
    </Field>
  );
}

/** Tagged prompts for a fixed time: multiplier x highest level x seconds, at least 1,000. */
function TagsPerStreamSecond({ config, set, levelList }: Omit<ConfigPart, "update"> & { levelList: string[] }) {
  const highestLevel = Math.max(1, ...levelList.map(Number).filter((level) => level > 0));
  const perStreamSecond = config.tags_per_stream_second ?? 2;
  const wanted = Math.round(perStreamSecond * highestLevel * config.duration_seconds);
  const written = Math.min(200000, Math.max(1000, wanted));
  return (
    <Field
      label="Tagged prompts per stream per second"
      full
      hint={`${perStreamSecond} × ${highestLevel} × ${config.duration_seconds} s = ${fmt(wanted, 0)} → ${fmt(written, 0)} tagged prompts per repetition (at least 1,000).`}
      info={
        "How many tagged prompts to write for a fixed time, per stream (concurrent request) and second, at the highest level.\nDefault: 2.\nRaise it: for very short answers.\nIf the prompts run out: GuideLLM ends the level early and AIPerf starts the list again."
      }
    >
      <NumberInput
        step={0.1}
        min={0.1}
        value={perStreamSecond}
        onChange={(v) => set("tags_per_stream_second", v)}
        required
      />
    </Field>
  );
}

/** 6 -> "0.1 min", 120 -> "2 min", 4380 -> "1 h 13 min". */
function timeText(seconds: number): string {
  const minutes = seconds / 60;
  if (minutes < 60) return `${fmt(minutes, Number.isInteger(minutes) ? 0 : 1)} min`;
  const whole = Math.round(minutes);
  return `${Math.floor(whole / 60)} h ${whole % 60} min`;
}

/** A fixed time is typed in minutes (steps of 0.1 = 6 s) and saved in seconds. */
function MinutesPerLevel({ config, set }: Omit<ConfigPart, "update">) {
  const minutes = Number((config.duration_seconds / 60).toFixed(2));
  return (
    <Field label="Minutes per level">
      <NumberInput
        step={0.1}
        min={0.1}
        max={60}
        value={minutes}
        onChange={(value) => set("duration_seconds", Math.round(value * 60))}
        required
      />
    </Field>
  );
}

/** Total requests per level for every mode, sideways: one column per level, scrolls when wide.
 *  A fixed time has no fixed count, so it shows the seconds, and the time with all repetitions. */
function TotalPerLevel({
  config,
  levelList,
  promptCount,
  minRequests,
}: {
  config: SuiteConfig;
  levelList: string[];
  promptCount: number;
  minRequests: number;
}) {
  const shownLevels = levelList.filter((level) => Number(level) > 0);
  const fixedTime = config.load_mode === "duration";
  const levelTime = config.duration_seconds * config.repetitions;
  const wholeTime = levelTime * shownLevels.length;
  const totalCell = (level: string) => {
    const total = requestsForLevel(config, Number(level), promptCount, minRequests);
    if (total === null)
      return (
        <td key={level} className="num">
          {timeText(config.duration_seconds)}
        </td>
      );
    // Warn when a level is very big, too small to send every prompt, or too small to keep its
    // concurrency busy (e.g. each prompt once, level > prompts).
    const warning = levelWarnings(total, Number(level), promptCount);
    return (
      <td key={level} className={"num" + (warning ? " warn-number" : "")}>
        {fmt(total, 0)}
        {warning && <Info warn text={warning} />}
      </td>
    );
  };
  return (
    <div className="field full">
      <div className="per-level-box">
        <div className="row justify-between">
          <span className="field-label">{fixedTime ? "Time per level" : "Total requests per level"}</span>
          {fixedTime && (
            <span className="per-level-total">
              Whole run: about {timeText(wholeTime)}
              <Info
                text={
                  "Time per level × repetitions × levels.\nPlus the warm-up requests and the pauses between stages."
                }
              />
            </span>
          )}
        </div>
        <div className="per-level-scroll">
          <table className="per-level-table">
            <tbody>
              <tr>
                <th scope="row">Concurrent requests</th>
                {shownLevels.map((level) => (
                  <td key={level} className="num">
                    {level}
                  </td>
                ))}
              </tr>
              <tr>
                <th scope="row">{fixedTime ? "Time per level" : "Total requests"}</th>
                {shownLevels.map(totalCell)}
              </tr>
              {fixedTime && (
                <tr>
                  <th scope="row">Total time ({config.repetitions} repetitions)</th>
                  {shownLevels.map((level) => (
                    <td key={level} className="num">
                      {timeText(levelTime)}
                    </td>
                  ))}
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
      {fixedTime && (
        <span className="hint">
          A fixed time: each level runs that long; how many requests depends on how fast the server answers.
        </span>
      )}
    </div>
  );
}

// ─── Suite form: engine options, advanced settings, summary ──────────────────

function GuideLLMOptions({ config, update }: ConfigPart) {
  const setOption = (key: keyof SuiteConfig["guidellm"], value: unknown) =>
    update({ guidellm: { ...config.guidellm, [key]: value } });
  return (
    <details className="advanced">
      <summary>GuideLLM options</summary>
      <div className="form-grid mt-12">
        <Field
          label="Warm-up share"
          info={
            "Part of each stage, at its start, that GuideLLM runs but leaves out of the statistics, so start-up effects do not count.\n0.1 = the first 10%.\n0 = count everything."
          }
        >
          <NumberInput
            step={0.05}
            min={0}
            max={0.5}
            value={config.guidellm.warmup_fraction}
            onChange={(v) => setOption("warmup_fraction", v)}
          />
        </Field>
        <Field
          label="Cool-down share"
          info="Same as warm-up, but for the end of each stage, when requests are finishing and the load is dropping."
        >
          <NumberInput
            step={0.05}
            min={0}
            max={0.5}
            value={config.guidellm.cooldown_fraction}
            onChange={(v) => setOption("cooldown_fraction", v)}
          />
        </Field>
        <label className="check">
          <input
            type="checkbox"
            checked={config.guidellm.http2}
            onChange={(e) => setOption("http2", e.target.checked)}
          />{" "}
          Use HTTP/2 when the server supports it
        </label>
      </div>
    </details>
  );
}

function AIPerfOptions({ config, update }: ConfigPart) {
  const setOption = (key: keyof SuiteConfig["aiperf"], value: unknown) =>
    update({ aiperf: { ...config.aiperf, [key]: value } });
  return (
    <details className="advanced">
      <summary>AIPerf options</summary>
      <div className="form-grid mt-12">
        <Field
          label="Request rate limit (req/s)"
          info={
            "0 = no limit: a new request starts as soon as one finishes.\nA number: also caps how many new requests start per second, like a steady stream of arriving users."
          }
        >
          <NumberInput
            step={0.1}
            min={0}
            value={config.aiperf.request_rate}
            onChange={(v) => setOption("request_rate", v)}
          />
        </Field>
        {config.aiperf.request_rate > 0 && (
          <Field
            label="Arrival pattern"
            info={
              "Constant: requests start evenly spaced.\nPoisson: random gaps with the same average, closer to real users."
            }
          >
            <SearchSelect
              ariaLabel="Arrival pattern"
              value={config.aiperf.arrival_pattern}
              onChange={(v: string) => setOption("arrival_pattern", v)}
              options={[
                { value: "constant", label: "Constant (evenly spaced)" },
                { value: "poisson", label: "Poisson (random, like real users)" },
              ]}
            />
          </Field>
        )}
        <Field
          label="Max worker processes"
          info="How many processes AIPerf sends the load from. Each one uses memory, more so with big prompt lists; 8 is enough for most tests. 0 lets AIPerf choose (up to 32, from the number of CPU cores)."
        >
          <NumberInput min={0} value={config.aiperf.workers_max} onChange={(v) => setOption("workers_max", v)} />
        </Field>
        <label className="check full">
          <input
            type="checkbox"
            checked={config.aiperf.use_server_token_count}
            onChange={(e) => setOption("use_server_token_count", e.target.checked)}
          />{" "}
          Use the token counts the server reports (recommended)
        </label>
        {!config.aiperf.use_server_token_count && (
          <Field
            label="Tokenizer"
            full
            info={
              "AIPerf then counts tokens itself and needs the model's tokenizer:\nA HuggingFace id: such as Qwen/Qwen3-0.6B (downloaded, needs internet).\nEmpty: AIPerf's built-in tokenizer, which only approximates the model's counts."
            }
          >
            <input value={config.aiperf.tokenizer} onChange={(e) => setOption("tokenizer", e.target.value)} />
          </Field>
        )}
      </div>
    </details>
  );
}

function AdvancedSettings({
  config,
  set,
  extra,
  setExtra,
}: ConfigPart & { extra: string; setExtra: (text: string) => void }) {
  return (
    <details className="advanced">
      <summary>Advanced settings</summary>
      <div className="form-grid mt-12">
        <Field
          label="API"
          info={
            "Chat completions: what almost every app uses (messages with roles).\nCompletions: sends the raw prompt text without the chat template."
          }
        >
          <SearchSelect
            ariaLabel="API"
            value={config.api_mode}
            onChange={(v: string) => set("api_mode", v)}
            options={[
              { value: "chat", label: "Chat completions" },
              { value: "completions", label: "Completions (raw prompt)" },
            ]}
          />
        </Field>
        <Field
          label="Warm-up requests"
          info={
            "Sent by the app before the engine starts measuring:\nWhy: the first slow requests (model waking up, caches filling) do not spoil the numbers.\nThe first one: also checks that the endpoint works."
          }
        >
          <ConfigNumber config={config} set={set} field="warmup_requests" />
        </Field>
        <Field label="Request timeout (s)" info="A request that takes longer than this is counted as failed.">
          <ConfigNumber config={config} set={set} field="request_timeout_s" />
        </Field>
        <Field
          label="Pause between stages (s)"
          info="Short rest between stages so one stage's leftovers do not affect the next."
        >
          <ConfigNumber config={config} set={set} field="cooldown_s" step={0.1} />
        </Field>
        <Field
          label="Extra request fields (JSON)"
          full
          info={
            'Added to every request as-is, for options this form does not have. Example for Qwen3: {"chat_template_kwargs": {"enable_thinking": false}} turns off the thinking phase.\n' +
            REQUEST_FIELDS_WARNING
          }
        >
          <textarea className="mono" value={extra} onChange={(e) => setExtra(e.target.value)} rows={3} />
        </Field>
      </div>
    </details>
  );
}

/** Plain-words summary of what the suite will do, shown above the Save button. */
function SuiteSummary({
  config,
  levelList,
  countList,
}: {
  config: SuiteConfig;
  levelList: string[];
  countList: string[];
}) {
  const cacheTest = isCacheTest(config);
  const stages = (cacheTest ? countList.length : levelList.length) * config.repetitions;
  return (
    <div className="alert info suite-summary">
      <div>
        <b>
          This suite runs {stages || 0} stage{stages === 1 ? "" : "s"}
        </b>{" "}
        <Info text={EXPLAIN.stage} />
      </div>
      <ul>
        {cacheTest ? (
          <li>
            <b>Unique prompt counts:</b> {countList.length} ({countList.join(", ")}), each with all its repetitions
            before the next, at concurrency {config.cache_concurrency ?? 1}
          </li>
        ) : (
          <li>
            <b>Concurrency levels:</b> {levelList.length} ({levelList.join(", ")})
          </li>
        )}
        <li>
          <b>Repetitions:</b> {config.repetitions}
          {cacheTest && ` (1 cold, ${Math.max(0, config.repetitions - 1)} warm)`}
        </li>
        <li>
          <b>Engine:</b> {ENGINE_LABELS[config.engine]}
        </li>
      </ul>
    </div>
  );
}

// ─── The Test suites page ───────────────────────────────────────────────────

export function SuitesPage({ user }: { user: User }) {
  // The list without prompt texts (much smaller); a suite is loaded in full when its window opens.
  const { data, error, reload, setError } = useLoad(() => api<Suite[]>("/suites?brief=true"), []);
  const dialog = useDialog();
  const [editing, setEditing] = useState<Suite | null | "new">(null);
  // Prompt set names for the hover text of the Prompt sets column.
  const promptSetList = useLoad(() => api<PromptSet[]>("/prompt-sets"), [], 0, "prompt-sets");
  const promptSetNames = new Map((promptSetList.data ?? []).map((p) => [p.id, p.name]));
  // Starting values for a new suite, from Settings -> Suite defaults.
  const [newDefaults, setNewDefaults] = useState<SuiteStartDefaults | undefined>(undefined);
  /** The suite window with the whole suite (the list has no prompt texts). */
  async function openSuite(suite: Suite) {
    try {
      setEditing(await api<Suite>(`/suites/${suite.id}`));
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function openNew() {
    setNewDefaults(await api<SuiteStartDefaults>("/settings/suite-defaults").catch(() => undefined));
    setEditing("new");
  }
  // The tab is kept in the address (#prompts, #system-prompts) so it survives a reload.
  const [tab, chooseTab] = useHashTab(["suites", "prompts", "system-prompts"] as const, "suites");
  const canEdit = can(user, "tester");
  const [ticked, setTicked] = useState<Set<string | number>>(new Set()); // rows ticked for Delete selected
  // A link /suites?suite=<id> (from Prompt sets -> Used by) shows the suites and opens that one.
  const [params, setParams] = useSearchParams();
  // A link /suites?promptset=<id> (from the Prompt sets column) opens the Prompt sets tab on that set.
  const [openPromptSet, setOpenPromptSet] = useState<number | null>(null);
  useEffect(() => {
    const wanted = Number(params.get("promptset"));
    if (!wanted) return;
    setParams({}, { replace: true });
    setOpenPromptSet(wanted);
    chooseTab("prompts");
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per link; the helpers are new on every render
  }, [params]);
  useEffect(() => {
    const wanted = Number(params.get("suite"));
    const suite = data?.find((s) => s.id === wanted);
    if (!wanted || !data) return;
    setParams({}, { replace: true });
    chooseTab("suites");
    if (suite && canEdit) openSuite(suite);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per link or list load; the helpers are new on every render
  }, [params, data]);

  // "Open in form" on an AI assistant card: the suite window opens filled in with its proposal.
  const location = useLocation();
  const [draft, setDraft] = useState<SuiteDraft | undefined>();
  const [formKey, setFormKey] = useState(0);
  useEffect(() => {
    const form = (location.state as { aiForm?: { kind: string; data: SuiteDraft } } | null)?.aiForm;
    if (form?.kind !== "suite" || !data) return;
    window.history.replaceState({ ...window.history.state, usr: null }, "");
    chooseTab("suites");
    const existing = form.data.suite_id ? data.find((s) => s.id === form.data.suite_id) : undefined;
    setDraft(form.data);
    setFormKey((k) => k + 1);
    setEditing(existing ?? "new");
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per navigation or list load; on every render it would reopen and reset the form
  }, [location.key, data]);
  useAiPage(tab === "prompts" ? "Test suites › Prompt sets tab" : "Test suites");

  /** Clone (a suite or one of its revisions): the New suite window filled in; saved only by its Save. */
  async function cloneFrom(draftPath: string) {
    try {
      const copy = await api<SuiteDraft>(draftPath);
      setDraft({ ...copy, cloned: true });
      setFormKey((k) => k + 1); // a fresh window, also over an open one
      setEditing("new");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function remove(suite: Suite) {
    const yes = await dialog.confirm({
      title: "Delete this test suite?",
      message: `"${suite.name}" will be removed. Its past runs are kept.`,
      confirmLabel: "Delete",
      danger: true,
    });
    if (!yes) return;
    try {
      await api(`/suites/${suite.id}`, "DELETE");
      reload();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const columns: Column<Suite>[] = [
    idColumn<Suite>(),
    {
      key: "name",
      label: "Name",
      value: (s) => s.name,
      filterText: (s) => `${s.name} #${s.id} ${s.description}`,
      wrap: true,
      render: (s) => (
        <>
          <b>{s.name}</b> <span className="muted small">#{s.id}</span>
          {s.locked && (
            <span className="badge ml-6" title="Built-in: view, use and clone">
              🔒 Built-in
            </span>
          )}
          {s.description && (
            <div className="muted small clip-text" title={s.description}>
              {s.description}
            </div>
          )}
        </>
      ),
    },
    { key: "engine", label: "Engine", pick: "shown", value: (s) => ENGINE_LABELS[s.config.engine] },
    { key: "load_type", label: "Load type", pick: "shown", value: (s) => loadTypeLabel(s.config) },
    { key: "load", label: "Load", pick: "shown", value: (s) => describeLoad(s.config), wrap: true },
    // Numbers only: the levels, or the one concurrency of a KV cache filling suite.
    {
      key: "concurrency",
      label: "Concurrency",
      pick: "shown",
      value: (s) =>
        isCacheTest(s.config) ? String(s.config.cache_concurrency ?? 1) : s.config.concurrency_levels.join(", "),
    },
    {
      key: "prompts",
      label: "Prompts",
      pick: "shown",
      num: true,
      value: (s) => promptCount(s.config),
      filterText: (s) => `${promptCount(s.config)} ${s.config.prompt_source === "saved" ? "prompt sets" : "custom"}`,
      render: (s) => (
        <>
          {promptCount(s.config)}
          <div className="muted small">{s.config.prompt_source === "saved" ? "prompt sets" : "custom"}</div>
        </>
      ),
    },
    // Hidden until the user turns it on in the Columns menu: the prompt sets the suite uses, by number.
    {
      key: "prompt_sets",
      label: "Prompt sets",
      pick: "hidden",
      value: (s) => (s.config.prompt_source === "saved" ? (s.config.prompt_set_ids ?? []).join(", ") : ""),
      filterText: (s) =>
        s.config.prompt_source === "saved"
          ? (s.config.prompt_set_ids ?? []).map((id) => `#${id} ${promptSetNames.get(id) ?? ""}`).join(" ")
          : "",
      render: (s) =>
        s.config.prompt_source === "saved" && s.config.prompt_set_ids?.length ? (
          <div className="used-by">
            {s.config.prompt_set_ids.map((id) => (
              <HoverTip key={id} text={promptSetNames.get(id) ?? `Prompt set #${id}`}>
                <Link to={`/suites?promptset=${id}`} onClick={(e) => e.stopPropagation()}>
                  #{id}
                </Link>
              </HoverTip>
            ))}
          </div>
        ) : (
          <span className="muted">–</span>
        ),
    },
    {
      key: "server",
      label: "Server metrics",
      pick: "hidden",
      value: (s) =>
        s.config.vllm?.enabled === false
          ? "off"
          : `${s.config.vllm?.metrics.length ?? 0} · every ${s.config.vllm?.interval_s ?? 1}s`,
    },
    { key: "created_by", label: "Created by", pick: "shown", value: (s) => s.created_by || null },
    // Built-in suites stay at the bottom (empty values sort last in both directions).
    {
      key: "created_at",
      label: "Date created",
      pick: "shown",
      value: (s) => (s.locked ? "" : s.created_at),
      filterText: (s) => fmtDate(s.created_at),
      render: (s) => fmtDate(s.created_at),
    },
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      stop: true,
      render: (s) => (
        <div className="row justify-end">
          {s.locked ? (
            <Button variant="outline" onClick={() => openSuite(s)}>
              View
            </Button>
          ) : (
            canEdit && (
              <Button variant="outline" onClick={() => openSuite(s)}>
                Edit
              </Button>
            )
          )}
          {canEdit && (
            <Button
              variant="outline"
              onClick={() => cloneFrom(`/suites/${s.id}/clone`)}
              title="Opens a new suite with these settings; nothing is saved until you press Save"
            >
              Clone
            </Button>
          )}
          {can(user, "admin") && !s.locked && (
            <Button variant="danger" onClick={() => remove(s)}>
              Delete
            </Button>
          )}
        </div>
      ),
    },
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Test suites</h1>
          <div className="muted">
            A suite is a reusable test recipe: what to send, how much load, and which engine measures it. Prompts can be
            saved once and used in many suites.
          </div>
        </div>
        {tab === "suites" && (
          <div className="row">
            {can(user, "admin") && (data?.length ?? 0) > 0 && (
              <MassDelete
                what="suite"
                items={(data ?? [])
                  .filter((x) => ticked.has(x.id))
                  .map((x) => ({ id: x.id, label: `#${x.id}-${x.name}` }))}
                remove={(id) => api(`/suites/${id}`, "DELETE")}
                onDone={() => {
                  setTicked(new Set());
                  reload();
                }}
              />
            )}
            {canEdit && <Button onClick={openNew}>New suite</Button>}
          </div>
        )}
      </div>
      <Tabs
        tabs={[
          { id: "suites", label: "Suites" },
          { id: "prompts", label: "Prompt sets" },
          { id: "system-prompts", label: "System prompts" },
        ]}
        active={tab}
        onChange={chooseTab}
      />
      {dialog.node}
      {tab === "prompts" ? (
        <PromptSetsTab user={user} openId={openPromptSet} onOpened={() => setOpenPromptSet(null)} />
      ) : tab === "system-prompts" ? (
        <SystemPromptsTab user={user} />
      ) : (
        <>
          <ErrorBox error={error} />
          <div className="card flush">
            {data && (
              <DataTable
                rows={data}
                columns={columns}
                rowKey={(s) => s.id}
                defaultSort={{ key: "id", desc: true }}
                storageKey="suites"
                empty="No test suites yet."
                selection={
                  can(user, "admin")
                    ? { selected: ticked, onChange: setTicked, canSelect: (s) => !s.locked }
                    : undefined
                }
              />
            )}
          </div>
        </>
      )}
      {editing && (
        <SuiteForm
          key={formKey}
          suite={editing === "new" ? null : editing}
          defaults={editing === "new" ? newDefaults : undefined}
          draft={draft}
          onClose={() => {
            setEditing(null);
            setDraft(undefined);
          }}
          onSaved={() => {
            setEditing(null);
            setDraft(undefined);
            reload();
          }}
          onClone={canEdit ? cloneFrom : undefined}
        />
      )}
    </>
  );
}
