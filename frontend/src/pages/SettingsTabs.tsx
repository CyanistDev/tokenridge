// Settings tabs (admin): Suite defaults, Storage, Planned tests. Trusted certificates are in
// Settings.tsx and SSO sign-in in SsoSettings.tsx.
import { FormEvent, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { fmt, fmtDate } from "../format";
import { EngineInfo, PauseSettings, ServerMetricsOptions } from "../types";
import { ErrorBox, Field, Info, Modal, NumberInput, SearchSelect, useLoad } from "../components";
import { CONCURRENCY_INFO, RandomOrderSwitch, ServerMetricsPicker, UniquePromptsSwitch } from "./Suites";

type SuiteDefaults = {
  engine: "guidellm" | "aiperf";
  max_tokens: number;
  concurrency_levels: number[];
  repetitions: number;
  vllm: ServerMetricsOptions;
  unique_prompts: boolean;
  tags_per_level: boolean;
  random_order: boolean;
};

/** Small "Saved." line that disappears after a few seconds. A new note restarts the 4 seconds
 * (the old timer is cleared, so it cannot hide the new note early); leaving the page clears it. */
function useSavedNote() {
  const [note, setNote] = useState("");
  const timer = useRef<number>();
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
  const [error, setError] = useState("");
  const saved = useSavedNote();
  const set = (key: keyof SuiteDefaults, value: unknown) => setValues({ ...values, [key]: value });

  async function save(event: FormEvent) {
    event.preventDefault();
    setError("");
    const body = {
      ...values,
      concurrency_levels: levels
        .split(/[,\s]+/)
        .filter(Boolean)
        .map(Number),
    };
    try {
      const result = await api<SuiteDefaults>("/settings/suite-defaults", "PUT", body);
      setValues(result);
      setLevels(result.concurrency_levels.join(", "));
      saved.show("Suite defaults saved. New suites start with these values.");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <form className="card stack" onSubmit={save}>
      <ErrorBox error={error} />
      {saved.node}
      <div className="form-grid">
        <Field label="Benchmark engine">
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
      <ServerMetricsPicker value={values.vllm} onChange={(v) => set("vllm", v)} isNew={false} />
      <div className="row justify-end">
        <button className="primary">Save defaults</button>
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
  counts: { runs: number; requests: number; samples: number };
};

function sizeText(bytes: number | null): string {
  if (bytes === null) return "unknown";
  if (bytes < 1024 * 1024) return `${fmt(bytes / 1024, 0)} KB`;
  if (bytes < 1024 ** 3) return `${fmt(bytes / 1024 ** 2, 1)} MB`;
  return `${fmt(bytes / 1024 ** 3, 2)} GB`;
}

export function StorageTab() {
  const info = useLoad(() => api<StorageInfo>("/settings/storage"), []);
  const [days, setDays] = useState<number | null>(null);
  const [error, setError] = useState("");
  const saved = useSavedNote();
  const current = days ?? info.data?.keep_details_days ?? 0;

  async function save(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      await api("/settings/storage", "PUT", { keep_details_days: current });
      info.reload();
      saved.show(
        current
          ? `Saved. Details older than ${current} days are removed once an hour.`
          : "Saved. Details are kept forever.",
      );
    } catch (e) {
      setError((e as Error).message);
    }
  }
  // "Delete old runs now": first a window listing every run that will be deleted, then Confirm delete.
  const [oldRuns, setOldRuns] = useState<OldRun[] | null>(null);
  async function showOldRuns() {
    setError("");
    if (!(info.data?.keep_details_days ?? 0))
      return setError("Set and save a number of days first; 0 means keep forever.");
    try {
      setOldRuns(await api<OldRun[]>("/settings/storage/old-runs"));
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function deleteOldRuns() {
    try {
      const done = await api<{ deleted: number }>("/settings/storage/delete-old-runs", "POST", {
        ids: oldRuns!.map((r) => r.id),
      });
      setOldRuns(null);
      saved.show(`Deleted ${done.deleted} run(s).`);
      info.reload();
    } catch (e) {
      setError((e as Error).message);
      setOldRuns(null);
    }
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
              <button type="button" onClick={() => setOldRuns(null)}>
                {oldRuns.length ? "Cancel" : "Close"}
              </button>
              {oldRuns.length > 0 && (
                <button type="button" className="primary danger-fill" onClick={deleteOldRuns}>
                  Confirm delete
                </button>
              )}
            </div>
          </div>
        </Modal>
      )}
      <div className="muted small">
        The database grows mainly with one row per request and the server readings taken during runs. Everything else is
        small.
      </div>
      <ErrorBox error={error || info.error} />
      {saved.node}
      {info.data && (
        <div className="tiles">
          <div className="card tile">
            <div className="label">Database</div>
            <div className="value">{sizeText(info.data.database_size_bytes)}</div>
            <div className="sub">
              {info.data.database === "sqlite" ? "SQLite file in the data volume" : "PostgreSQL"}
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
          <button type="button" className="danger" onClick={showOldRuns}>
            Delete old runs now
          </button>
          <button className="primary">Save</button>
        </div>
      </form>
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
  const [error, setError] = useState("");
  const saved = useSavedNote();
  async function save(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      setValues(await api<PlannedSettings>("/settings/planned-tests", "PUT", values));
      saved.show("Saved.");
    } catch (e) {
      setError((e as Error).message);
    }
  }
  return (
    <form className="card stack" onSubmit={save}>
      <ErrorBox error={error} />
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
        <button className="primary">Save</button>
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

/** Settings -> Pauses: how long a run set waits for Continue after a "Pause after" line, and what then. */
function PausesForm({ initial }: { initial: PauseSettings }) {
  const [values, setValues] = useState(initial);
  const [error, setError] = useState("");
  const saved = useSavedNote();
  async function save(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      setValues(await api<PauseSettings>("/settings/pauses", "PUT", values));
      saved.show("Saved.");
    } catch (e) {
      setError((e as Error).message);
    }
  }
  const choices: { id: PauseSettings["when_over"]; label: string; explain: string }[] = [
    { id: "continue", label: "Continue", explain: "The set goes on by itself, as if Continue was pressed." },
    {
      id: "cancel",
      label: "Cancel the rest",
      explain: "The runs of the set that have not started are cancelled, with a note why.",
    },
  ];
  return (
    <form className="card stack" onSubmit={save}>
      <ErrorBox error={error} />
      {saved.node}
      <div className="form-grid">
        <Field
          label="Longest wait for Continue (minutes)"
          hint="1 to 1,440 (one day)."
          info="How long a run set waits after a line with Pause after. The New run window shows this next to the button."
        >
          <NumberInput
            min={1}
            max={1440}
            value={values.max_wait_minutes}
            onChange={(v) => setValues({ ...values, max_wait_minutes: v })}
            required
          />
        </Field>
      </div>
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
        <button className="primary">Save</button>
      </div>
    </form>
  );
}

export function PausesTab() {
  const settings = useLoad(() => api<PauseSettings>("/settings/pauses"), []);
  return (
    <section className="stack">
      <div className="muted small">
        In the New run window, <b>Pause after</b> on a line makes the run set stop after that line's run and wait until
        someone presses <b>Continue</b> on the Runs page. Everything else in the queue waits too.
      </div>
      <ErrorBox error={settings.error} />
      {settings.data && <PausesForm key={JSON.stringify(settings.data)} initial={settings.data} />}
    </section>
  );
}
