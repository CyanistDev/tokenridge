// Settings tabs (admin): Suite defaults, Storage, Planned tests. Trusted certificates are in
// Settings.tsx and SSO (OpenID Connect) in SsoSettings.tsx.
import { FormEvent, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { fmt, fmtDate, sizeText } from "../format";
import { TASK_LIMIT_TEXT } from "../texts";
import { AuditSettings, EngineInfo, PauseSettings, ServerMetricsOptions } from "../types";
import { ErrorBox, Field, Info, Modal, NumberInput, SearchSelect, useAction, useLoad } from "../components";
import { BashWarning } from "../components/ToolTaskPanel";
import {
  CONCURRENCY_INFO,
  LOAD_TYPE_OPTIONS,
  RandomOrderSwitch,
  ServerMetricsPicker,
  UniquePromptsSwitch,
} from "./Suites";
import { Button } from "@/components/ui/button";

type SuiteDefaults = {
  load_type?: "concurrency" | "kv_cache";
  engine: "guidellm" | "aiperf";
  max_tokens: number;
  concurrency_levels: number[];
  repetitions: number;
  vllm: ServerMetricsOptions;
  unique_prompts: boolean;
  tags_per_level: boolean;
  random_order: boolean;
  /** Starting values when a new suite's load type is KV cache filling. */
  kv_cache: {
    max_tokens: number;
    repetitions: number;
    cache_counts: number[];
    cache_concurrency: number;
    /** The same as the top-level vllm: one server metrics setting for both load types. */
    vllm?: ServerMetricsOptions;
  };
};

/** "10, 20, 50" -> [10, 20, 50]. */
const numberList = (text: string) =>
  text
    .split(/[,\s]+/)
    .filter(Boolean)
    .map(Number);

/** Small "Saved." line that disappears after a few seconds. A new note restarts the 4 seconds
 * (the old timer is cleared, so it cannot hide the new note early); leaving the page clears it. */
function useSavedNote() {
  const [note, setNote] = useState("");
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const show = (text: string) => {
    window.clearTimeout(timer.current);
    setNote(text);
    timer.current = window.setTimeout(() => setNote(""), 4000);
  };
  return { node: note ? <div className="alert info">{note}</div> : null, show };
}

// ------------------------------------------------------------------ Suite defaults

function DefaultsForm({ initial }: { initial: SuiteDefaults }) {
  const engines = useLoad(() => api<EngineInfo[]>("/engines"), []);
  const [values, setValues] = useState(initial);
  const [levels, setLevels] = useState(initial.concurrency_levels.join(", "));
  const [counts, setCounts] = useState(initial.kv_cache.cache_counts.join(", "));
  const action = useAction();
  const saved = useSavedNote();
  const set = (key: keyof SuiteDefaults, value: unknown) => setValues({ ...values, [key]: value });
  const setCache = (key: keyof SuiteDefaults["kv_cache"], value: unknown) =>
    setValues({ ...values, kv_cache: { ...values.kv_cache, [key]: value } });

  async function save(event: FormEvent) {
    event.preventDefault();
    const body = {
      ...values,
      concurrency_levels: numberList(levels),
      kv_cache: { ...values.kv_cache, cache_counts: numberList(counts) },
    };
    const ok = await action.run(async () => {
      const result = await api<SuiteDefaults>("/settings/suite-defaults", "PUT", body);
      setValues(result);
      setLevels(result.concurrency_levels.join(", "));
      setCounts(result.kv_cache.cache_counts.join(", "));
    });
    if (ok) saved.show("Suite defaults saved. New suites start with these values.");
  }

  return (
    <form className="card stack" onSubmit={save}>
      <ErrorBox error={action.error} />
      {saved.node}
      <div className="form-grid">
        <Field
          label="Load type"
          info="The load type the New suite window starts with. Its values come from the matching section below."
        >
          <SearchSelect
            ariaLabel="Load type"
            value={values.load_type ?? "concurrency"}
            onChange={(v: "concurrency" | "kv_cache") => set("load_type", v)}
            options={LOAD_TYPE_OPTIONS}
          />
        </Field>
        <Field label="Benchmark engine" info="The engine new suites start with, for both load types.">
          <SearchSelect
            ariaLabel="Engine"
            value={values.engine}
            onChange={(v: string) => set("engine", v)}
            options={
              engines.data
                ? engines.data.map((e) => ({ value: e.id, label: `${e.label} v${e.version}` }))
                : [{ value: values.engine, label: values.engine }]
            }
          />
        </Field>
      </div>
      <ServerMetricsPicker value={values.vllm} onChange={(v) => set("vllm", v)} isNew={false} />

      <h3 className="m-0 mt-2 border-t border-border pt-4 text-base font-semibold">Speed under load (concurrency)</h3>
      <div className="form-grid">
        <Field label="Max output tokens" info="The longest answer the model may write, in tokens.">
          <NumberInput min={1} value={values.max_tokens} onChange={(v) => set("max_tokens", v)} required />
        </Field>
        <Field label="Concurrency levels to test" hint="Comma separated, e.g. 1, 2, 4, 8." info={CONCURRENCY_INFO}>
          <input value={levels} onChange={(e) => setLevels(e.target.value)} required />
        </Field>
        <Field
          label="Repetitions (to average)"
          info="How many times the whole test is repeated, to show the average and how much the repetitions differ."
        >
          <NumberInput min={1} value={values.repetitions} onChange={(v) => set("repetitions", v)} required />
        </Field>
      </div>
      <UniquePromptsSwitch
        checked={values.unique_prompts}
        onChange={(v) => set("unique_prompts", v)}
        perLevel={values.tags_per_level ?? true}
        onPerLevel={(v) => set("tags_per_level", v)}
      />
      <RandomOrderSwitch checked={values.random_order ?? true} onChange={(v) => set("random_order", v)} />

      <h3 className="m-0 mt-2 border-t border-border pt-4 text-base font-semibold">KV cache filling</h3>
      <div className="muted small">
        Used when a new suite starts as, or is switched to, KV cache filling. No warm-up, and the prompts keep their
        order.
      </div>
      <div className="form-grid">
        <Field
          label="Unique prompt counts to test"
          hint="Comma separated, e.g. 10, 20, 50, 100, 1000."
          info="How many different prompts each test step sends; each count is tested on its own, from small to large."
        >
          <input value={counts} onChange={(e) => setCounts(e.target.value)} required />
        </Field>
        <Field
          label="Concurrency"
          info={"Requests in flight at once, the same for every count.\n1: the cleanest numbers."}
        >
          <NumberInput
            min={1}
            max={10000}
            value={values.kv_cache.cache_concurrency}
            onChange={(v) => setCache("cache_concurrency", v)}
            required
          />
        </Field>
        <Field
          label="Max output tokens"
          info="The longest answer the model may write. Short answers keep the test about reading the prompts."
        >
          <NumberInput
            min={1}
            value={values.kv_cache.max_tokens}
            onChange={(v) => setCache("max_tokens", v)}
            required
          />
        </Field>
        <Field
          label="Repetitions"
          info="At least 2: repetition 1 fills the cache (cold), the later ones show whether it held (warm)."
        >
          <NumberInput
            min={2}
            value={values.kv_cache.repetitions}
            onChange={(v) => setCache("repetitions", v)}
            required
          />
        </Field>
      </div>
      <div className="row justify-end">
        <Button>Save defaults</Button>
      </div>
    </form>
  );
}

export function DefaultsTab() {
  const defaults = useLoad(() => api<SuiteDefaults>("/settings/suite-defaults"), []);
  return (
    <section className="stack">
      <div className="muted small">
        Starting values of the <b>New suite</b> window. Existing suites do not change. Each suite can still be set
        differently.
      </div>
      <ErrorBox error={defaults.error} />
      {defaults.data && <DefaultsForm key={JSON.stringify(defaults.data)} initial={defaults.data} />}
    </section>
  );
}

// ------------------------------------------------------------------ Storage

type OldRun = { id: number; name: string; status: string; finished_at: string };
type StorageInfo = {
  keep_details_days: number;
  database: string;
  database_size_bytes: number | null;
  database_version: string | null; // 0001-0007, then the app version that made each update
  counts: { runs: number; requests: number; samples: number };
  pictures: { count: number; bytes: number };
};

export function StorageTab() {
  const info = useLoad(() => api<StorageInfo>("/settings/storage"), []);
  const [days, setDays] = useState<number | null>(null);
  const action = useAction();
  const saved = useSavedNote();
  const current = days ?? info.data?.keep_details_days ?? 0;

  async function save(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(() => api("/settings/storage", "PUT", { keep_details_days: current }));
    if (!ok) return;
    info.reload();
    saved.show(
      current
        ? `Saved. Details older than ${current} days are removed once an hour.`
        : "Saved. Details are kept forever.",
    );
  }
  // "Delete old runs now": first a window listing every run that will be deleted, then Confirm delete.
  const [oldRuns, setOldRuns] = useState<OldRun[] | null>(null);
  async function showOldRuns() {
    await action.run(async () => {
      if (!(info.data?.keep_details_days ?? 0))
        throw new Error("Set and save a number of days first; 0 means keep forever.");
      setOldRuns(await api<OldRun[]>("/settings/storage/old-runs"));
    });
  }
  async function deleteOldRuns() {
    const ok = await action.run(async () => {
      const done = await api<{ deleted: number }>("/settings/storage/delete-old-runs", "POST", {
        ids: oldRuns!.map((r) => r.id),
      });
      setOldRuns(null);
      saved.show(`Deleted ${done.deleted} run(s).`);
      info.reload();
    });
    if (!ok) setOldRuns(null);
  }

  return (
    <section className="stack">
      {oldRuns && (
        <Modal title="Delete old runs" onClose={() => setOldRuns(null)}>
          <div className="stack">
            {oldRuns.length === 0 ? (
              <div>No runs finished more than {info.data?.keep_details_days} days ago.</div>
            ) : (
              <>
                <div>
                  These {oldRuns.length} run(s) finished more than {info.data?.keep_details_days} days ago. They are
                  deleted completely: results, charts and downloads. This cannot be undone.
                </div>
                <ul className="old-runs">
                  {oldRuns.map((r) => (
                    <li key={r.id}>
                      <a href={`/runs/${r.id}`} target="_blank" rel="noreferrer">
                        #{r.id}-{r.name}
                      </a>
                      <span className="muted small">
                        {r.status} · {fmtDate(r.finished_at)}
                      </span>
                    </li>
                  ))}
                </ul>
              </>
            )}
            <div className="modal-foot">
              <Button variant="outline" type="button" onClick={() => setOldRuns(null)}>
                {oldRuns.length ? "Cancel" : "Close"}
              </Button>
              {oldRuns.length > 0 && (
                <Button variant="destructive" type="button" onClick={deleteOldRuns}>
                  Confirm delete
                </Button>
              )}
            </div>
          </div>
        </Modal>
      )}
      <div className="muted small">
        The database grows mainly with one row per request and the server readings taken during runs. Everything else is
        small.
      </div>
      <ErrorBox error={action.error || info.error} />
      {saved.node}
      {info.data && (
        <div className="tiles">
          <div className="card tile">
            <div className="label">Database</div>
            <div className="value">{sizeText(info.data.database_size_bytes)}</div>
            <div className="sub">
              {info.data.database === "sqlite" ? "SQLite file in the data volume" : "PostgreSQL"}
              {info.data.database_version && ` · version ${info.data.database_version}`}{" "}
              <Info text="Same as the app version." />
            </div>
          </div>
          <div className="card tile">
            <div className="label">Runs</div>
            <div className="value">{fmt(info.data.counts.runs, 0)}</div>
            <div className="sub">deleted only with "Delete old runs now"</div>
          </div>
          <div className="card tile">
            <div className="label">
              Request rows
              <Info text="One row per request sent: its time to first token, latency, tokens and error. Used by the requests CSV." />
            </div>
            <div className="value">{fmt(info.data.counts.requests, 0)}</div>
            <div className="sub">can be removed after N days</div>
          </div>
          <div className="card tile">
            <div className="label">
              Over-time readings
              <Info text="Server metrics read during the stages, used by the 'Over time' charts of a run." />
            </div>
            <div className="value">{fmt(info.data.counts.samples, 0)}</div>
            <div className="sub">can be removed after N days</div>
          </div>
          <div className="card tile">
            <div className="label">
              Pictures
              <Info text="Pictures on the prompts of prompt sets, kept while a prompt set, suite or run uses them. Unused ones are removed once an hour, a day after upload." />
            </div>
            <div className="value">{sizeText(info.data.pictures.bytes)}</div>
            <div className="sub">{fmt(info.data.pictures.count, 0)} pictures, part of the database</div>
          </div>
        </div>
      )}
      <form className="card stack" onSubmit={save}>
        <div className="form-grid">
          <Field
            label="Keep per-request details for (days)"
            hint="0 = keep forever."
            info={
              "Request rows and over-time readings of runs that finished more than this many days ago are deleted once an hour.\nKept forever: run summaries, every chart except 'Over time', the PDF and the summary, stage and server CSVs.\nThe run page then says the details were removed."
            }
          >
            <NumberInput min={0} max={3650} value={current} onChange={setDays} required />
          </Field>
        </div>
        <div className="row justify-end">
          <Button variant="danger" type="button" onClick={showOldRuns}>
            Delete old runs now
          </Button>
          <Button>Save</Button>
        </div>
      </form>
    </section>
  );
}

// ------------------------------------------------------------------ Audit log

const EVENT_TYPES: { id: keyof Omit<AuditSettings, "keep_days" | "enabled">; label: string; explain: string }[] = [
  {
    id: "changes",
    label: "Changes",
    explain: "Creating, editing and deleting items, runs, users, groups and settings.",
  },
  { id: "sign_ins", label: "Sign-ins and sign-outs", explain: "Each sign-in and sign-out, with the address." },
  {
    id: "failed_sign_ins",
    label: "Failed sign-ins",
    explain: "Wrong passwords and failed SSO sign-ins, with the address.",
  },
  { id: "agent_sign_ups", label: "Agent sign-ups", explain: "Agents signing up, and sign-ups with an unknown token." },
];

function AuditForm({ initial }: { initial: AuditSettings }) {
  const [values, setValues] = useState(initial);
  const action = useAction();
  const saved = useSavedNote();
  async function save(event: FormEvent) {
    event.preventDefault();
    if (await action.run(() => api("/settings/audit", "PUT", values))) saved.show("Saved.");
  }
  return (
    <form className="card stack" onSubmit={save}>
      <ErrorBox error={action.error} />
      {saved.node}
      <label className="check metric-check">
        <input
          type="checkbox"
          checked={values.enabled}
          onChange={(e) => setValues({ ...values, enabled: e.target.checked })}
        />
        <span>
          <b>Enable audit log</b>
          <div className="muted small">Off (default): nothing is recorded.</div>
        </span>
      </label>
      <div className={values.enabled ? "" : "is-off"}>
        <b>Event types</b> <Info text={"All on by default.\nChanging these settings is always recorded."} />
      </div>
      {EVENT_TYPES.map((type) => (
        <label key={type.id} className={"check metric-check sub-option" + (values.enabled ? "" : " is-off")}>
          <input
            type="checkbox"
            disabled={!values.enabled}
            checked={values[type.id]}
            onChange={(e) => setValues({ ...values, [type.id]: e.target.checked })}
          />
          <span>
            <b>{type.label}</b>
            <div className="muted small">{type.explain}</div>
          </span>
        </label>
      ))}
      <div className="form-grid">
        <Field
          label="Keep logs for (days)"
          hint="0 = keep forever."
          info={"Lines older than this many days are deleted once an hour.\nDefault: 365 days."}
        >
          <NumberInput
            min={0}
            max={3650}
            value={values.keep_days}
            onChange={(keep_days) => setValues({ ...values, keep_days })}
            required
          />
        </Field>
      </div>
      <div className="row justify-end">
        <Button disabled={action.busy}>Save</Button>
      </div>
    </form>
  );
}

export function AuditTab() {
  const settings = useLoad(() => api<AuditSettings>("/settings/audit"), []);
  return (
    <section className="stack">
      <div className="muted small">
        What the <Link to="/audit">Audit log</Link> records and how long it keeps it.
      </div>
      <ErrorBox error={settings.error} />
      {settings.data && <AuditForm initial={settings.data} />}
    </section>
  );
}

// ------------------------------------------------------------------ Planned tests

type PlannedSettings = { missed: "start" | "wait" | "skip"; wait_minutes: number };
const MISSED_CHOICES: { id: PlannedSettings["missed"]; label: string; explain: string }[] = [
  {
    id: "wait",
    label: "Wait, then start",
    explain: "Start it a few minutes after the app is back, so models that start with it have time to load.",
  },
  {
    id: "start",
    label: "Start at once",
    explain: "Start it as soon as the app is back. May fail if the model server is still starting.",
  },
  {
    id: "skip",
    label: "Skip it",
    explain: 'Do not start it. A repeating test waits for its next time; a one-off test is marked "skipped".',
  },
];

function PlannedForm({ initial }: { initial: PlannedSettings }) {
  const [values, setValues] = useState(initial);
  const action = useAction();
  const saved = useSavedNote();
  async function save(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(async () =>
      setValues(await api<PlannedSettings>("/settings/planned-tests", "PUT", values)),
    );
    if (ok) saved.show("Saved.");
  }
  return (
    <form className="card stack" onSubmit={save}>
      <ErrorBox error={action.error} />
      {saved.node}
      <div className="field-label">
        <b>When a planned test was due while the app was off</b>
        <Info
          text={
            "The app checks for due tests every 10 seconds while it runs.\nIf it was stopped (for example the PC restarted) at a test's planned time, that test was missed.\nThis decides what happens to it when the app is back."
          }
        />
      </div>
      <div className="stack gap-6">
        {MISSED_CHOICES.map((c) => (
          <label key={c.id} className="check metric-check">
            <input
              type="radio"
              name="missed"
              checked={values.missed === c.id}
              onChange={() => setValues({ ...values, missed: c.id })}
            />
            <span>
              <b>{c.label}</b>
              <div className="muted small">{c.explain}</div>
            </span>
          </label>
        ))}
      </div>
      {values.missed === "wait" && (
        <div className="form-grid">
          <Field label="Minutes to wait after the app starts" hint="1 to 120.">
            <NumberInput
              min={1}
              max={120}
              value={values.wait_minutes}
              onChange={(v) => setValues({ ...values, wait_minutes: v })}
              required
            />
          </Field>
        </div>
      )}
      <div className="row justify-end">
        <Button>Save</Button>
      </div>
    </form>
  );
}

export function PlannedTab() {
  const settings = useLoad(() => api<PlannedSettings>("/settings/planned-tests"), []);
  return (
    <section className="stack">
      <div className="muted small">
        Planned tests start by themselves at their time, but only while the app is running.
      </div>
      <ErrorBox error={settings.error} />
      {settings.data && <PlannedForm key={JSON.stringify(settings.data)} initial={settings.data} />}
    </section>
  );
}

/** The hint under a longest-time box: a warning (custom tasks) or a quiet note (endpoint tasks) at 0. */
function LimitHint({ minutes, warn }: { minutes: number; warn: boolean }) {
  if (minutes > 0) return <span className="hint">0 = no limit.</span>;
  return warn ? (
    <span className="hint warn-text">No limit: a task can run forever and hold up its agent.</span>
  ) : (
    <span className="hint">No limit (the default): a run takes as long as it needs.</span>
  );
}

/** Settings -> Tasks: the longest custom task (pauses, kubectl / helm / curl) and the longest endpoint
 *  task (one run), and what a pause does when its wait is over. */
function TasksForm({ initial }: { initial: PauseSettings }) {
  const [values, setValues] = useState(initial);
  const action = useAction();
  const saved = useSavedNote();
  async function save(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(async () => setValues(await api<PauseSettings>("/settings/pauses", "PUT", values)));
    if (ok) saved.show("Saved.");
  }
  const choices: { id: PauseSettings["when_over"]; label: string; explain: string }[] = [
    { id: "continue", label: "Continue", explain: "The set goes on by itself, as if Continue was pressed." },
    {
      id: "cancel",
      label: "Cancel the rest",
      explain: "The runs of the set that have not started are cancelled.",
    },
  ];
  return (
    <form className="card stack" onSubmit={save}>
      <ErrorBox error={action.error} />
      {saved.node}
      <div className="form-grid">
        <Field
          label="Longest custom task time (minutes)"
          hint={<LimitHint minutes={values.max_wait_minutes} warn />}
          info={TASK_LIMIT_TEXT.custom}
        >
          <NumberInput
            min={0}
            max={100000}
            value={values.max_wait_minutes}
            onChange={(v) => setValues({ ...values, max_wait_minutes: v })}
            required
          />
        </Field>
        <Field
          label="Longest endpoint task time (minutes)"
          hint={<LimitHint minutes={values.max_run_minutes} warn={false} />}
          info={TASK_LIMIT_TEXT.endpoint}
        >
          <NumberInput
            min={0}
            max={100000}
            value={values.max_run_minutes}
            onChange={(v) => setValues({ ...values, max_run_minutes: v })}
            required
          />
        </Field>
        <Field
          label="Give up after / time limit (minutes)"
          hint="Default 2. Can be edited for each task in run creation."
          info={TASK_LIMIT_TEXT.defaultTime}
        >
          <NumberInput
            min={1}
            max={values.max_run_minutes || 100000}
            value={values.give_up_minutes}
            onChange={(v) => setValues({ ...values, give_up_minutes: v })}
            required
          />
        </Field>
      </div>
      <label className="check metric-check">
        <input
          type="checkbox"
          checked={values.testers_use_tools}
          onChange={(e) => setValues({ ...values, testers_use_tools: e.target.checked })}
        />
        <span>
          <b>Testers can use kubectl, helm and curl tasks</b> <Info text={TASK_LIMIT_TEXT.testersUseTools} />
          <div className="muted small">Off (default): only admins; testers can't choose them.</div>
        </span>
      </label>
      <label className="check metric-check">
        <input
          type="checkbox"
          checked={values.bash_enabled}
          onChange={(e) => setValues({ ...values, bash_enabled: e.target.checked })}
        />
        <span>
          <b>Enable bash tasks</b> <Info text={TASK_LIMIT_TEXT.bashEnabled} />
          <div className="muted small">Off (default): nobody can add bash tasks, admins included.</div>
        </span>
      </label>
      <label className={"check metric-check sub-option" + (values.bash_enabled ? "" : " is-off")}>
        <input
          type="checkbox"
          checked={values.testers_use_bash}
          disabled={!values.bash_enabled}
          onChange={(e) => setValues({ ...values, testers_use_bash: e.target.checked })}
        />
        <span>
          <b>Testers can use bash tasks</b> <Info text={TASK_LIMIT_TEXT.testersUseBash} />
          <div className="muted small">Off (default): only admins; testers can't choose them.</div>
        </span>
      </label>
      <BashWarning />
      <h3 className="m-0 mt-2 border-t border-border pt-4 text-base font-semibold">Pause</h3>
      <div className="field-label">
        <b>When nobody pressed Continue in time</b>
      </div>
      <div className="stack gap-6">
        {choices.map((c) => (
          <label key={c.id} className="check metric-check">
            <input
              type="radio"
              name="when_over"
              checked={values.when_over === c.id}
              onChange={() => setValues({ ...values, when_over: c.id })}
            />
            <span>
              <b>{c.label}</b>
              <div className="muted small">{c.explain}</div>
            </span>
          </label>
        ))}
      </div>
      <div className="row justify-end">
        <Button>Save</Button>
      </div>
    </form>
  );
}

export function TasksTab() {
  const settings = useLoad(() => api<PauseSettings>("/settings/pauses"), []);
  return (
    <section className="stack">
      <div className="muted small">
        The tasks of a run set in the New run window: <b>endpoint tasks</b> (each one run) and <b>custom tasks</b> (a
        pause that waits for <b>Continue</b>, kubectl, helm, curl and bash). These limits stop a task that takes too
        long.
      </div>
      <ErrorBox error={settings.error} />
      {settings.data && <TasksForm key={JSON.stringify(settings.data)} initial={settings.data} />}
    </section>
  );
}
