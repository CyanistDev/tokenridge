// Shapes of the data the server sends (runs, suites, endpoints, settings).
import { can } from "./api";
import { mean } from "./format";

export type Role = "none" | "reader" | "tester" | "admin";

export type User = { username: string; role: Role; source: "local" | "sso"; display_name: string; groups: string[] };

export type Stat = { mean: number; std: number; min: number; max: number; n: number };

/** Averages of one concurrency level. "metrics" = request results measured by the engine;
 *  "server" = numbers vLLM reported on /metrics. The two are kept apart. */
export type Level = {
  concurrency: number;
  repetitions: number;
  metrics: Record<string, Stat>;
  server: Record<string, Stat>;
  /** KV cache filling only ("concurrency" is then the count of unique prompts): repetition 1 (cold)
   *  and repetitions 2+ (warm), averaged the same way. */
  cold?: LevelPart;
  warm?: LevelPart;
};

export type LevelPart = { repetitions: number; metrics: Record<string, Stat>; server: Record<string, Stat> };

export type Endpoint = {
  id: number;
  name: string;
  base_url: string;
  model: string;
  metrics_url: string;
  effective_metrics_url: string;
  has_api_key: boolean;
  tls_verify: boolean;
  notes: string;
  ai_default: boolean; // chosen when an AI assistant chat starts
  ai_only: boolean; // used only by the AI assistant, not offered for test runs
  created_at: string;
};

export type EngineId = "guidellm" | "aiperf";

export type EngineInfo = { id: EngineId; label: string; version: string };

/** A vLLM metric the app knows (catalogue from the server). */
export type ServerMetricInfo = {
  name: string;
  kind: "gauge" | "counter" | "histogram";
  label: string;
  explain: string;
  default: boolean;
};

export type ServerMetricsOptions = { enabled: boolean; interval_s: number; metrics: string[] };

export type SuiteConfig = {
  engine: EngineId;
  guidellm: { warmup_fraction: number; cooldown_fraction: number; http2: boolean };
  aiperf: {
    request_rate: number;
    arrival_pattern: "constant" | "poisson";
    workers_max: number;
    use_server_token_count: boolean;
    tokenizer: string;
  };
  api_mode: "chat" | "completions";
  system_prompt: string;
  /** custom = prompts typed into the suite; saved = the prompt sets prompt_set_ids, in order. */
  prompt_source?: "custom" | "saved";
  prompt_set_ids?: number[];
  prompts: string[];
  max_tokens: number;
  temperature: number;
  concurrency_levels: number[];
  /** prompts = each prompt once per level; requests = a fixed number; duration = a fixed time. */
  load_mode: "prompts" | "per_stream" | "requests" | "duration";
  requests_per_level: number;
  duration_seconds: number;
  /** Fixed time, when the time is up: let running requests finish (default) or cancel them. GuideLLM always cancels. */
  duration_end?: "finish" | "cancel";
  repetitions: number;
  warmup_requests: number;
  request_timeout_s: number;
  vllm: ServerMetricsOptions;
  cooldown_s: number;
  extra_body: Record<string, unknown>;
  /** Avoid prefix-cache hits: a random tag before each prompt (missing = off, older suites). */
  unique_prompts?: boolean;
  /** With unique_prompts: new tags at every level, not only every repetition. */
  tags_per_level?: boolean;
  /** Prompts in a new random order at every level and repetition (missing = off, older suites). */
  random_order?: boolean;
  /** Fixed time with unique tags: tagged prompts per stream per second (default 2). */
  tags_per_stream_second?: number;
  /** A fixed number as factor x highest level; null/absent = typed in (Custom). */
  requests_factor?: number | null;
  /** The multiplier never gives fewer requests than this; null = the prompt count (default). */
  requests_min?: number | null;
  /** Load type (missing = concurrency, older suites). kv_cache = "KV cache filling". */
  load_type?: "concurrency" | "kv_cache";
  /** KV cache filling: unique prompt counts to test, and the one concurrency they run at. */
  cache_counts?: number[];
  cache_concurrency?: number;
};

/** A test suite; built-in ones (locked) can be viewed, used and cloned, not changed. */
export type Suite = {
  id: number;
  name: string;
  description: string;
  locked?: boolean;
  config: SuiteConfig;
  created_by: string;
  created_at: string;
  updated_at: string;
};

/** A prompt set. Lists carry the count, total size and a preview of the first prompt; `prompts`
 * (each up to 1,000,000 characters) only comes when one set is opened. Built-in sets are locked. */
export type PromptSet = {
  id: number;
  name: string;
  description: string;
  source: string;
  locked: boolean;
  count: number;
  characters: number;
  preview: string;
  prompts?: string[];
  created_by: string;
  created_at: string;
  updated_at: string;
  /** Suites that tick this set. */
  used_by: { id: number; name: string }[];
};

export type Reproduce = {
  install: string;
  command: string;
  files: Record<string, string>;
  note: string;
  concurrency?: number;
  level?: number;
};

/** One stage's server numbers: counter growth, histogram summaries, gauge readings. */
export type StageServerValues = {
  available: boolean;
  counters?: Record<string, { delta: number; per_s: number }>;
  histograms?: Record<string, { count: number; mean: number; p50: number; p95: number; p99: number }>;
  gauges?: Record<string, { avg?: number; max?: number }>;
};

export type Stage = {
  id: number;
  repetition: number;
  concurrency: number;
  started_at: string;
  metrics: Record<string, number>;
  /** Server numbers of the stage as the runner stored them (missing or available: false = none). */
  vllm?: StageServerValues;
  /** Server values of this stage with the same flat keys as a level's "server" part. */
  server?: Record<string, number>;
};

export type Run = {
  id: number;
  name: string;
  notes: string;
  status: string;
  error: string;
  suite_id: number | null;
  suite_name: string;
  endpoint_id: number | null;
  endpoint_name: string;
  endpoint_url: string;
  model: string;
  engine: string;
  engine_label: string;
  created_by: string;
  created_at: string;
  /** The suite's load type the run used (missing = concurrency). */
  load_type?: "concurrency" | "kv_cache";
  /** What each level of a concurrency run sent ("Each level sends"). */
  load_mode?: SuiteConfig["load_mode"];
  started_at: string | null;
  finished_at: string | null;
  /** Label of the run (its entry's name, or made from its kwargs; "" for a plain run); group_id = id of the set's first run. */
  variant: string;
  group_id: number | null;
  /** "Pause after" this run of a set; a paused run (status "paused") waits for Continue until paused_until. */
  pause_after?: boolean;
  paused_until?: string | null;
  /** When this run started to wait for Continue (stays set after it went on). */
  paused_at?: string | null;
  /** For a paused run: what happens when the wait is over (Settings -> Pauses). */
  pause_when_over?: "continue" | "cancel" | null;
  /** Run page only: every run of the set, for the variant switcher. */
  group?: SetMember[];
  live: { progress: number; text: string; stage: number; stages: number } | null;
  headline?: {
    concurrency: number;
    output_tokens_per_s: number | null;
    ttft_ms_p50: number | null;
    latency_ms_p95: number | null;
  };
  config?: SuiteConfig;
  summary?: {
    by_concurrency: Level[];
    top_errors: { error: string; count: number }[];
    engine?: string;
    engine_label?: string;
    engine_version?: string;
    details_deleted_at?: string; // set when old per-request details were removed (Settings -> Storage)
    reproduce?: Reproduce | null;
    /** KV cache filling: the server's KV cache size read at the start (null = not reported). */
    kv_cache?: { tokens: number; prefix_caching: boolean | null } | null;
  };
  stages?: Stage[];
};

export type PlannedTest = {
  id: number;
  name: string;
  suite_name: string;
  endpoint_names: string[];
  missing_endpoints: number;
  model: string;
  notes: string;
  run_at: string;
  repeat: "once" | "hourly" | "daily" | "weekly" | "custom";
  /** Cron expression in UTC for a repeating test ("" for once). */
  cron: string;
  enabled: boolean;
  state: "planned" | "paused" | "done" | "failed" | "skipped";
  created_by: string;
  last_run_at: string | null;
  last_run_ids: number[];
  last_error: string;
};

/** One line of the New run endpoint list: an endpoint, an optional name, and request fields (kwargs). */
/** One run of a set, for the tabs of the run page (with its "Pause after" details). */
export type SetMember = {
  id: number;
  variant: string;
  status: string;
  pause_after?: boolean;
  paused_at?: string | null;
  /** On the run before a pause: the pause's own name ("" = "Pause"). */
  pause_name?: string;
  paused_until?: string | null;
  pause_when_over?: "continue" | "cancel" | null;
};

export type RunEntry = {
  endpoint_id: number;
  name: string;
  fields: Record<string, unknown>;
  pause_after?: boolean;
  pause_minutes?: number;
  continue_on_failure?: boolean;
  pause_name?: string;
};

/** GET /runs/{id}/clone: what the New run window opens with for Clone (nothing is started). */
export type CloneData = {
  name: string;
  suite_id: number | null;
  // Only from an AI assistant proposal ("Open in form"): when to start, and the planned time.
  when?: "now" | "later" | "saved";
  start_at?: string;
  repeat?: string;
  cron?: string;
  suite_changed: boolean;
  notes: string;
  entries: RunEntry[];
  missing_endpoints: string[];
};

/** Settings -> Pauses: how long a set waits for Continue after a "Pause after" line, and what happens then. */
export type PauseSettings = { max_wait_minutes: number; when_over: "continue" | "cancel" };

/** AI assistant: one chat of the signed-in user. */
export type AiChat = { id: number; title: string; created_at: string; updated_at: string };

/** What a Confirm on an assistant's card would send (shown on the card, run only on Confirm). */
export type AiProposal = {
  title: string;
  summary: string[];
  method: string;
  path: string;
  body: unknown;
  name_field: string | null;
  api_key_field: boolean;
  form: { kind: "suite" | "run"; data: Record<string, unknown> } | null;
  danger: boolean;
};

export type AiQuestion = { question: string; options: { label: string; explanation?: string }[]; multiple: boolean };

/** One message of a chat: user, assistant (text, thinking, tool calls) or tool (a result or a card). */
export type AiMessage = {
  id: number;
  role: "user" | "assistant" | "tool";
  content: string;
  created_at: string;
  thinking?: string;
  tool_calls?: { id: string; name: string }[];
  follow_ups?: string[];
  tool_call_id?: string;
  name?: string;
  args?: Record<string, unknown>;
  state?: "done" | "error" | "pending" | "answered" | "skipped" | "cancelled" | "failed";
  proposal?: AiProposal;
  question?: AiQuestion;
  result?: string;
  link?: string | null;
};

export type AiChatDetail = AiChat & { answering: boolean; messages: AiMessage[] };
