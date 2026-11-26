import { FormEvent, useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { api, can } from "../api";
import { NAME_MAX, TEXT_MAX, ENGINE_LABELS } from "../constants";
import { levelsText, loadTypeLabel, statusLabel, pauseWaitNote, fmt, fmtDate, fmtDuration } from "../format";
import { CloneData, Endpoint, PlannedTest, Run, Suite, User } from "../types";
import {
  CharCount,
  Column,
  DataTable,
  ErrorBox,
  Field,
  MassDelete,
  Modal,
  SearchSelect,
  StatusBadge,
  useLoad,
} from "../components";
import { describeLoad } from "./Suites";
import { TaskList, entriesToRows, EntryRow, parseEntries } from "../components/TaskList";
import { defaultStartTime, Repeat, RepeatPicker, toLocalInput } from "../components/RepeatPicker";
import { AskAiButton } from "../components/AiPanel";
import { useAiForm, useAiPage } from "../ai";

/**
 * A line of the Runs list: a single run, a set of runs started together (children), or one
 * run inside an opened set (isChild).
 */
type RunRow = Run & { key: string; children?: RunRow[]; isChild?: boolean };

/** Status of a set: running or queued while any of its runs is; completed when all are. */
function setStatus(runs: Run[]): string {
  const has = (status: string) => runs.some((r) => r.status === status);
  if (has("running")) return "running";
  if (has("paused")) return "paused"; // waits for Continue after a "Pause after" line
  if (runs.every((r) => r.status === "saved")) return "saved"; // saved for later, waits for Run
  if (has("queued")) return "queued";
  if (runs.every((r) => r.status === "completed")) return "completed";
  return has("failed") ? "failed" : "cancelled";
}

/** One row per single run and one per set (each run of the set kept as a child). */
function toRows(runs: Run[]): RunRow[] {
  const sets = new Map<number, Run[]>();
  const rows: RunRow[] = [];
  for (const run of runs) {
    if (run.group_id === null) rows.push({ ...run, key: `run-${run.id}` });
    else sets.set(run.group_id, [...(sets.get(run.group_id) ?? []), run]);
  }
  for (const [groupId, members] of sets) {
    const ordered = [...members].sort((a, b) => a.id - b.id);
    const first = ordered[0];
    const running = ordered.find((r) => r.live);
    const best = ordered
      .filter((r) => r.headline)
      .sort((a, b) => (b.headline!.output_tokens_per_s ?? 0) - (a.headline!.output_tokens_per_s ?? 0))[0];
    const finished = ordered.every((r) => r.finished_at) ? ordered[ordered.length - 1].finished_at : null;
    rows.push({
      ...first,
      key: `set-${groupId}`,
      id: groupId,
      status: setStatus(ordered),
      live: running?.live
        ? { ...running.live, text: `${running.variant || running.endpoint_name}: ${running.live.text}` }
        : null,
      headline: best?.headline,
      finished_at: finished,
      children: ordered.map((r) => ({ ...r, key: `run-${r.id}`, isChild: true })),
    });
  }
  return rows;
}

/** The New run window. With `clone` it opens filled in from an earlier run (Clone on the run page). */
function NewRunForm({
  onClose,
  onStarted,
  onPlanned,
  clone,
}: {
  onClose: () => void;
  onStarted: (runs: Run[]) => void;
  onPlanned: () => void;
  clone?: CloneData;
}) {
  const suites = useLoad(() => api<Suite[]>("/suites"), []);
  const endpoints = useLoad(() => api<Endpoint[]>("/endpoints"), []);
  const [name, setName] = useState(clone?.name ?? "");
  const [suiteId, setSuiteId] = useState<number | "">(clone?.suite_id ?? "");
  const [entries, setEntries] = useState<EntryRow[]>(() => (clone ? entriesToRows(clone.entries) : []));
  const [notes, setNotes] = useState(clone?.notes ?? "");
  const [error, setError] = useState("");
  // "now" starts at once; "later" creates a planned test; "saved" keeps it until someone presses Run.
  const [when, setWhen] = useState<"now" | "later" | "saved">(clone?.when ?? "now");
  const [startAt, setStartAt] = useState(() =>
    clone?.start_at ? toLocalInput(new Date(clone.start_at)) : defaultStartTime(),
  );
  const [repeat, setRepeat] = useState<Repeat>((clone?.repeat as Repeat) ?? "once");
  const [cron, setCron] = useState(clone?.cron ?? ""); // Custom (cron) only; presets are made from the start time
  const suite = suites.data?.find((s) => s.id === suiteId);
  useAiForm({
    kind: "run",
    title: "New run window",
    values: {
      name,
      suite_id: suiteId,
      suite_name: suite?.name,
      tasks: entries.map((row) => ({
        kind: row.kind,
        on: row.enabled,
        endpoint_id: row.endpointId,
        label: row.name,
        request_fields: row.fields,
      })),
      notes,
      when,
      start_at: when === "later" ? startAt : undefined,
      repeat: when === "later" ? repeat : undefined,
    },
  });

  async function submit(event: FormEvent) {
    event.preventDefault();
    const parsed = parseEntries(entries, endpoints.data ?? []);
    if (typeof parsed === "string") return setError(parsed);
    // Each run uses its endpoint's model (set on the Endpoints page).
    const body = { name, suite_id: suiteId, entries: parsed, notes };
    try {
      if (when === "later") {
        // The browser turns the local time into an exact moment (with time zone) for the server.
        await api("/schedules", "POST", { ...body, run_at: new Date(startAt).toISOString(), repeat, cron });
        onPlanned();
      } else {
        onStarted(await api<Run[]>("/runs", "POST", { ...body, save_only: when === "saved" }));
      }
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <Modal title="Start a benchmark run" onClose={onClose} actions={<AskAiButton />}>
      <form onSubmit={submit} className="stack">
        <ErrorBox error={error || suites.error || endpoints.error} />
        {/* Clone: what could not be copied as it was. */}
        {clone && clone.suite_id === null && (
          <div className="alert info">The suite of the cloned run was deleted. Choose a suite.</div>
        )}
        {clone?.suite_changed && (
          <div className="alert info">
            The suite was changed after the cloned run. The clone uses its current settings.
          </div>
        )}
        {clone && clone.missing_endpoints.length > 0 && (
          <div className="alert info">
            Not cloned, because their endpoint was deleted: {clone.missing_endpoints.join(", ")}.
          </div>
        )}
        <div className="form-grid">
          <Field label="Run name" hint={<CharCount value={name} max={NAME_MAX} />} full>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Baseline before tuning"
              maxLength={NAME_MAX}
              required
              autoFocus
            />
          </Field>
          <div className="field full">
            <span className="field-label">Test suite</span>
            {/* Searchable: open it and type a name, #ID or description (react-select). */}
            <SearchSelect
              ariaLabel="Test suite"
              placeholder="Search or choose a suite…"
              noOptions="No suite matches"
              required
              value={suiteId === "" ? null : suiteId}
              onChange={(id: number | null) => setSuiteId(id ?? "")}
              options={(suites.data ?? []).map((s) => ({
                value: s.id,
                label: `#${s.id} ${s.name}`,
                detail: `${ENGINE_LABELS[s.config.engine]} · ${loadTypeLabel(s.config)} · ${describeLoad(s.config)}`,
                search: s.description,
              }))}
            />
          </div>
          {suite && (
            <div className="suite-summary full">
              <div>
                <b>{suite.name}</b> · engine <b>{ENGINE_LABELS[suite.config.engine]}</b> · {describeLoad(suite.config)}
              </div>
              <div className="muted">{suite.description || "No description."}</div>
              <div className="muted small">
                {levelsText(suite.config)} · {suite.config.prompts.length}{" "}
                {suite.config.prompt_source === "saved" ? "prompt-set" : "custom"} prompt
                {suite.config.prompts.length === 1 ? "" : "s"} · max {suite.config.max_tokens} output tokens
              </div>
            </div>
          )}
          {endpoints.data && (
            <TaskList endpoints={endpoints.data.filter((e) => !e.ai_only)} rows={entries} onChange={setEntries} />
          )}
          <Field label="Notes" full hint={<CharCount value={notes} max={TEXT_MAX} />}>
            <input value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={TEXT_MAX} />
          </Field>
          <div className="full">
            <div className="field">When to start</div>
            <div className="row gap-18 mt-4">
              <label className="check">
                <input type="radio" name="when" checked={when === "now"} onChange={() => setWhen("now")} /> Now
              </label>
              <label className="check">
                <input type="radio" name="when" checked={when === "later"} onChange={() => setWhen("later")} /> Start
                later
              </label>
              <label className="check">
                <input type="radio" name="when" checked={when === "saved"} onChange={() => setWhen("saved")} /> Save for
                later
              </label>
            </div>
          </div>
          {when === "later" && (
            <>
              <RepeatPicker
                startAt={startAt}
                onStartAt={setStartAt}
                repeat={repeat}
                onRepeat={setRepeat}
                cron={cron}
                onCron={setCron}
              />
            </>
          )}
        </div>
        <div className="modal-foot">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button className="primary">
            {when === "later" ? "Plan test" : when === "saved" ? "Save" : "Start run"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** The paused run of a row: the row itself, or the paused run inside a set. */
function pausedRun(run: RunRow): Run | null {
  return run.status === "paused" ? (run.children?.find((c) => c.status === "paused") ?? run) : null;
}

/** Small "Continue" button next to the "paused" badge, the same height as the badge. */
function ContinueButton({ run, user, onDone }: { run: RunRow; user: User; onDone: () => void }) {
  const paused = pausedRun(run);
  const [error, setError] = useState("");
  if (!paused) return null;
  const go = (event: React.MouseEvent) => {
    event.stopPropagation(); // the row itself opens the run
    api(`/runs/${paused.id}/continue`, "POST").then(onDone, (e) => setError(e.message));
  };
  // The button, and under it what happens when nobody presses it (readers see only the text).
  return (
    <div className="continue-box">
      {can(user, "tester") && (
        <button type="button" className="badge-button" onClick={go} title="Let the set go on with its next run">
          Continue
        </button>
      )}
      <span className="muted small">{pauseWaitNote(paused.paused_until, paused.pause_when_over)}</span>
      {error && <span className="error-text small">{error}</span>}
    </div>
  );
}

/** Small "Run now" next to the "never run" badge: puts a run (or set) saved for later in the queue. */
function RunSavedButton({ run, user, onDone }: { run: RunRow; user: User; onDone: () => void }) {
  const [error, setError] = useState("");
  if (!can(user, "tester")) return null;
  const go = (event: React.MouseEvent) => {
    event.stopPropagation(); // the row itself opens the run
    api(`/runs/${run.id}/start`, "POST").then(onDone, (e) => setError(e.message));
  };
  return (
    <>
      <button type="button" className="badge-button" onClick={go}>
        Run now
      </button>
      {error && <span className="error-text small">{error}</span>}
    </>
  );
}

export function RunsPage({ user }: { user: User }) {
  const { data, error, reload } = useLoad(() => api<Run[]>("/runs"), [], 3000);
  const [creating, setCreating] = useState(false);
  // Clone (run page): /runs?clone=<id> opens the New run window filled in from that run.
  const [params, setParams] = useSearchParams();
  const [clone, setClone] = useState<CloneData | undefined>();
  const [cloneError, setCloneError] = useState("");
  useEffect(() => {
    const cloneId = params.get("clone");
    if (!cloneId) return;
    setParams({}, { replace: true }); // a reload does not open it again
    api<CloneData>(`/runs/${cloneId}/clone`).then(
      (data) => {
        setClone(data);
        setCreating(true);
      },
      (e) => setCloneError(e.message),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  const closeForm = () => {
    setCreating(false);
    setClone(undefined);
  };
  // "Open in form" on an AI assistant card: the New run window opens filled in with its proposal.
  const location = useLocation();
  const [formKey, setFormKey] = useState(0);
  useEffect(() => {
    const form = (location.state as { aiForm?: { kind: string; data: Partial<CloneData> } } | null)?.aiForm;
    if (form?.kind !== "run") return;
    window.history.replaceState({ ...window.history.state, usr: null }, "");
    setClone({
      name: "",
      suite_id: null,
      notes: "",
      entries: [],
      ...form.data,
      suite_changed: false,
      missing_endpoints: [],
    });
    setFormKey((k) => k + 1);
    setCreating(true);
  }, [location.key]);
  useAiPage("Runs list");
  const planned = useLoad(() => api<PlannedTest[]>("/schedules"), [], 15000);
  const upcoming = (planned.data ?? []).filter((p) => p.enabled).sort((a, b) => a.run_at.localeCompare(b.run_at));
  const [selected, setSelected] = useState<number[]>([]);
  const navigate = useNavigate();
  const rows = data ? toRows(data) : null;
  /** Run ids behind a line: the set's runs, or the run itself. */
  const idsOf = (row: RunRow) => (row.children ? row.children.map((c) => c.id) : [row.id]);
  /** Tick or untick a line; a set ticks all its runs (for Compare). */
  const toggle = (row: RunRow) => {
    const ids = idsOf(row);
    const all = ids.every((id) => selected.includes(id));
    setSelected(
      all ? selected.filter((s) => !ids.includes(s)) : [...selected, ...ids.filter((id) => !selected.includes(id))],
    );
  };
  /** Where a click on a line goes: a set opens its first run (the run page has a switcher). */
  const pageOf = (row: RunRow) => `/runs/${row.children ? row.children[0].id : row.id}`;

  const columns: Column<RunRow>[] = [
    {
      key: "select",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      stop: true,
      render: (row) => (
        <input
          type="checkbox"
          checked={idsOf(row).every((id) => selected.includes(id))}
          onChange={() => toggle(row)}
          aria-label={`Select ${row.isChild ? row.variant : row.name}`}
        />
      ),
    },
    {
      key: "name",
      label: "Run",
      value: (r) => r.name,
      wrap: true,
      filterText: (r) =>
        `${r.name} #${r.id} ${r.variant} ${(r.children ?? []).map((c) => `${c.variant} #${c.id}`).join(" ")}`,
      render: (r) =>
        r.isChild ? (
          <div style={{ paddingLeft: "1.2rem" }}>
            <Link to={`/runs/${r.id}`} onClick={(e) => e.stopPropagation()}>
              ↳ <b>{r.variant || r.endpoint_name}</b>
            </Link>
            <div className="muted small">#{r.id}</div>
          </div>
        ) : r.children ? (
          <>
            <Link to={pageOf(r)} onClick={(e) => e.stopPropagation()}>
              <b>{r.name}</b>
            </Link>
            <div className="muted small">
              {r.children.length} runs: {r.children.map((c) => c.variant || c.endpoint_name).join(", ")}
              {" · "}
              <Link to={`/compare?ids=${idsOf(r).join(",")}`} onClick={(e) => e.stopPropagation()}>
                Compare
              </Link>
            </div>
          </>
        ) : (
          <>
            <Link to={`/runs/${r.id}`} onClick={(e) => e.stopPropagation()}>
              <b>{r.name}</b>
            </Link>
            <div className="muted small">
              #{r.id}
              {r.variant && ` · ${r.variant}`}
            </div>
          </>
        ),
    },
    {
      key: "status",
      label: "Status",
      value: (r) => statusLabel(r.status),
      className: "status-col",
      render: (run) => (
        <>
          {/* Split in two halves: left the status and "1 of 2 done", right Continue and its wait note
              (only while a set waits after "Pause after"; otherwise the right half is empty). */}
          <div className="status-split">
            <div>
              <StatusBadge status={run.status} />
              {run.children && (
                <div className="muted small">
                  {run.children.filter((c) => c.status === "completed").length} of {run.children.length} done
                </div>
              )}
            </div>
            {/* Right half: Run for a run saved for later, Continue for a paused set. */}
            {run.status === "saved" ? (
              <div>
                <RunSavedButton run={run} user={user} onDone={reload} />
              </div>
            ) : (
              <ContinueButton run={run} user={user} onDone={reload} />
            )}
          </div>
          {run.live && !pausedRun(run) && (
            <div style={{ marginTop: 6, minWidth: 120 }}>
              <div className="progress">
                <div style={{ width: `${run.live.progress * 100}%` }} />
              </div>
              <div className="muted small clip-text">{run.live.text}</div>
            </div>
          )}
        </>
      ),
    },
    {
      key: "endpoint",
      label: "Endpoint / model",
      value: (r) => r.endpoint_name,
      filterText: (r) =>
        `${r.endpoint_name} ${r.model} ${(r.children ?? []).map((c) => `${c.endpoint_name} ${c.model}`).join(" ")}`,
      wrap: true,
      render: (r) => {
        // A set over several endpoints names how many; open it to see each.
        const several = new Set((r.children ?? []).map((c) => c.endpoint_id)).size > 1;
        return several ? (
          <span className="muted">{new Set(r.children!.map((c) => c.endpoint_name)).size} endpoints</span>
        ) : (
          <>
            {r.endpoint_name}
            <div className="muted small mono">{r.model}</div>
          </>
        );
      },
    },
    { key: "suite", label: "Suite", value: (r) => r.suite_name, wrap: true },
    { key: "load_type", label: "Load type", value: (r) => loadTypeLabel(r) },
    { key: "engine", label: "Engine", value: (r) => r.engine_label },
    {
      key: "peak",
      label: "Peak tok/s",
      num: true,
      className: "min-num",
      value: (r) => r.headline?.output_tokens_per_s ?? null,
      render: (r) =>
        r.headline ? (
          <>
            {fmt(r.headline.output_tokens_per_s)}
            <div className="muted small">at concurrency {r.headline.concurrency}</div>
          </>
        ) : (
          "–"
        ),
    },
    {
      key: "ttft",
      label: "TTFT p50",
      num: true,
      className: "min-num",
      value: (r) => r.headline?.ttft_ms_p50 ?? null,
      render: (r) => (r.headline ? `${fmt(r.headline.ttft_ms_p50)} ms` : "–"),
    },
    { key: "created_by", label: "Created by", value: (r) => r.created_by },
    {
      key: "created_at",
      label: "Date created",
      value: (r) => r.created_at,
      filterText: (r) => fmtDate(r.created_at),
      render: (r) => (
        <>
          {fmtDate(r.created_at)}
          {r.started_at && <div className="muted small">took {fmtDuration(r.started_at, r.finished_at)}</div>}
        </>
      ),
    },
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Runs</h1>
          <div className="muted">
            Every benchmark that was started. Click a column name to sort, type under it to filter.
          </div>
        </div>
        <div className="row">
          <button
            disabled={selected.length < 2 || selected.length > 8}
            onClick={() => navigate(`/compare?ids=${selected.join(",")}`)}
            title="Tick 2 to 8 runs to compare them"
          >
            Compare{selected.length > 0 && ` (${selected.length})`}
          </button>
          {can(user, "admin") && (
            <MassDelete
              what="run"
              items={(data ?? [])
                .filter((r) => selected.includes(r.id))
                .map((r) => ({ id: r.id, label: `#${r.id}-${r.name}${r.variant ? ` (${r.variant})` : ""}` }))}
              remove={(id) => api(`/runs/${id}`, "DELETE")}
              onDone={() => {
                setSelected([]);
                reload();
              }}
            />
          )}
          {can(user, "tester") && (
            <button className="primary" onClick={() => setCreating(true)}>
              New run
            </button>
          )}
        </div>
      </div>
      <ErrorBox error={error || cloneError} />
      {upcoming.length > 0 && (
        <div className="alert info mb-12">
          <b>
            {upcoming.length} planned test{upcoming.length === 1 ? "" : "s"}.
          </b>{" "}
          Next: “{upcoming[0].name}” at {fmtDate(upcoming[0].run_at)}. <Link to="/planned">See planned tests</Link>
        </div>
      )}
      <div className="card flush">
        {rows && (
          <DataTable
            rows={rows}
            columns={columns}
            rowKey={(r) => r.key}
            defaultSort={{ key: "created_at", desc: true }}
            storageKey="runs"
            subRows={(r) => r.children}
            onRowClick={(r) => navigate(pageOf(r))}
            empty={<>No runs yet.{can(user, "tester") && " Add an endpoint, then start a run."}</>}
          />
        )}
      </div>
      {creating && (
        <NewRunForm
          key={formKey}
          onClose={closeForm}
          onPlanned={() => navigate("/planned")}
          clone={clone}
          onStarted={(runs) => {
            closeForm();
            // One run or one set: open it (the run page of a set switches between its runs).
            navigate(`/runs/${runs[0].id}`);
          }}
        />
      )}
    </>
  );
}
