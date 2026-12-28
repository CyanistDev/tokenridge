import { FormEvent, useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { api, can } from "../api";
import { NAME_MAX, TEXT_MAX, ENGINE_LABELS } from "../constants";
import {
  levelsText,
  isCacheTest,
  loadModeName,
  loadTypeLabel,
  statusLabel,
  pauseWaitNote,
  statusOfSet,
  fmt,
  fmtDate,
  fmtDuration,
  shortEngineName,
  promptCount,
  newestFirst,
} from "../format";
import { CloneData, Endpoint, PlannedTest, Run, Suite, User } from "../types";
import {
  AgentSelect,
  CharCount,
  Column,
  DataTable,
  ErrorBox,
  Field,
  HoverTip,
  Info,
  MassDelete,
  Modal,
  SearchSelect,
  StatusBadge,
  useAction,
  useLoad,
  idColumn,
} from "../components";
import { describeLoad } from "./Suites";
import { TaskList, entriesToRows, EntryRow, parseEntries } from "../components/TaskList";
import { defaultStartTime, Repeat, RepeatPicker, toLocalInput } from "../components/RepeatPicker";
import { AskAiButton } from "../components/AiPanel";
import { useAiForm, useAiPage } from "../ai";
import { AGENT_TEXT } from "../texts";
import { Button } from "@/components/ui/button";
import { RunsOverview } from "./RunsOverview";

/**
 * A line of the Runs list: a single run, a set of runs started together (children), or one
 * run inside an opened set (isChild).
 */
type RunRow = Run & { key: string; children?: RunRow[]; isChild?: boolean };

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
      status: statusOfSet(ordered),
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

/** The New run window. With `clone` it opens filled in from an earlier run (Clone on the run page);
 *  with `editOf` too, it edits that run saved for later and replaces it when saved. */
function NewRunForm({
  onClose,
  onStarted,
  onPlanned,
  clone,
  editOf,
  isAdmin,
}: {
  isAdmin: boolean;
  onClose: () => void;
  onStarted: (runs: Run[]) => void;
  onPlanned: () => void;
  clone?: CloneData;
  editOf?: number;
}) {
  const suites = useLoad(() => api<Suite[]>("/suites?brief=true"), []);
  const endpoints = useLoad(() => api<Endpoint[]>("/endpoints"), [], 0, "endpoints");
  const [name, setName] = useState(clone?.name ?? "");
  const [suiteId, setSuiteId] = useState<number | "">(clone?.suite_id ?? "");
  const [entries, setEntries] = useState<EntryRow[]>(() => (clone ? entriesToRows(clone.entries) : []));
  const [notes, setNotes] = useState(clone?.notes ?? "");
  // One agent runs the whole set; the only agent is picked by AgentSelect itself.
  const [agentId, setAgentId] = useState<number | null>(clone?.agent_id ?? null);
  const action = useAction();
  // "now" starts at once; "later" creates a planned test; "saved" keeps it until someone presses Run.
  const [when, setWhen] = useState<"now" | "later" | "saved">(clone?.when ?? (editOf ? "saved" : "now"));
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
      agent_id: agentId,
      when,
      start_at: when === "later" ? startAt : undefined,
      repeat: when === "later" ? repeat : undefined,
    },
  });

  const source = editOf ? "saved run" : "cloned run";

  async function submit(event: FormEvent) {
    event.preventDefault();
    await action.run(async () => {
      const parsed = parseEntries(entries, endpoints.data ?? []);
      if (typeof parsed === "string") throw new Error(parsed);
      if (agentId === null) throw new Error("Pick the agent that runs the test.");
      // Each run uses its endpoint's model (set on the Endpoints page).
      const body = { name, suite_id: suiteId, entries: parsed, notes, agent_id: agentId };
      if (editOf) {
        onStarted(await api<Run[]>(`/runs/${editOf}/saved`, "PUT", { ...body, save_only: when === "saved" }));
      } else if (when === "later") {
        // The browser turns the local time into an exact moment (with time zone) for the server.
        await api("/schedules", "POST", { ...body, run_at: new Date(startAt).toISOString(), repeat, cron });
        onPlanned();
      } else {
        onStarted(await api<Run[]>("/runs", "POST", { ...body, save_only: when === "saved" }));
      }
    });
  }

  return (
    <Modal title={editOf ? "Edit saved run" : "Start a benchmark run"} onClose={onClose} actions={<AskAiButton />}>
      <form onSubmit={submit} className="stack">
        <ErrorBox error={action.error || suites.error || endpoints.error} />
        {/* Clone or edit: what could not be copied as it was. */}
        {clone && clone.suite_id === null && (
          <div className="alert info">The suite of the {source} was deleted. Choose a suite.</div>
        )}
        {clone?.suite_changed && (
          <div className="alert info">The suite was changed after the {source}. Its current settings are used.</div>
        )}
        {clone && clone.missing_endpoints.length > 0 && (
          <div className="alert info">
            Left out, because their endpoint was deleted: {clone.missing_endpoints.join(", ")}.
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
              newestFirst
              placeholder="Search or choose a suite…"
              noOptions="No suite matches"
              required
              value={suiteId === "" ? null : suiteId}
              onChange={(id: number | null) => setSuiteId(id ?? "")}
              options={newestFirst(suites.data).map((s) => ({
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
                {levelsText(suite.config)} · {promptCount(suite.config)}{" "}
                {suite.config.prompt_source === "saved" ? "prompt-set" : "custom"} prompt
                {promptCount(suite.config) === 1 ? "" : "s"} · max {suite.config.max_tokens} output tokens
              </div>
              {!!suite.config.picture_count && (
                <div className="alert warn mt-8">
                  The prompts of this suite have {fmt(suite.config.picture_count, 0)} picture
                  {suite.config.picture_count === 1 ? "" : "s"}: every endpoint needs a model that reads pictures (a
                  vision model).
                </div>
              )}
            </div>
          )}
          <div className="field full">
            <span className="field-label">
              Agent <Info text={AGENT_TEXT.runFrom} />
            </span>
            <AgentSelect value={agentId} onChange={setAgentId} ariaLabel="Agent" />
          </div>
          {endpoints.data && (
            <TaskList
              endpoints={endpoints.data.filter((e) => !e.ai_only)}
              rows={entries}
              onChange={setEntries}
              isAdmin={isAdmin}
            />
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
              {!editOf && (
                <label className="check">
                  <input type="radio" name="when" checked={when === "later"} onChange={() => setWhen("later")} /> Start
                  later
                </label>
              )}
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
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button>{when === "later" ? "Plan test" : when === "saved" ? "Save" : "Start run"}</Button>
        </div>
      </form>
    </Modal>
  );
}

/** Why a queued run (or the next run of a queued set) has not started yet, or "". */
function waitReason(run: RunRow): string {
  if (run.status !== "queued") return "";
  const next = run.children ? run.children.find((c) => c.status === "queued") : run;
  return next?.wait_reason ?? "";
}

/** The paused run of a row: the row itself, or the paused run inside a set. */
function pausedRun(run: RunRow): Run | null {
  return run.status === "paused" ? (run.children?.find((c) => c.status === "paused") ?? run) : null;
}

/** Small "Continue" button next to the "paused" badge, the same height as the badge. */
function ContinueButton({ run, user, onDone }: { run: RunRow; user: User; onDone: () => void }) {
  const paused = pausedRun(run);
  const action = useAction();
  if (!paused) return null;
  const go = (event: React.MouseEvent) => {
    event.stopPropagation(); // the row itself opens the run
    action.run(() => api(`/runs/${paused.id}/continue`, "POST")).then((ok) => ok && onDone());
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
      {action.error && <span className="error-text small">{action.error}</span>}
    </div>
  );
}

/** Small "Run now" next to the "never run" badge: puts a run (or set) saved for later in the queue. */
function RunSavedButton({ run, user, onDone }: { run: RunRow; user: User; onDone: () => void }) {
  const action = useAction();
  if (!can(user, "tester")) return null;
  const go = (event: React.MouseEvent) => {
    event.stopPropagation(); // the row itself opens the run
    action.run(() => api(`/runs/${run.id}/start`, "POST")).then((ok) => ok && onDone());
  };
  return (
    <>
      <button type="button" className="badge-button" onClick={go}>
        Run now
      </button>
      {action.error && <span className="error-text small">{action.error}</span>}
    </>
  );
}

export function RunsPage({ user }: { user: User }) {
  // Every 3 s while a run is queued, running or paused (progress moves); every 10 s when nothing runs.
  const [pollMs, setPollMs] = useState(3000);
  const { data, error, reload } = useLoad(() => api<Run[]>("/runs"), [], pollMs);
  const busy = (data ?? []).some((run) => ["queued", "running", "paused"].includes(run.status));
  useEffect(() => setPollMs(busy ? 3000 : 10000), [busy]);
  const [creating, setCreating] = useState(false);
  // Clone (run page): /runs?clone=<id> opens the New run window filled in from that run.
  const [params, setParams] = useSearchParams();
  const [clone, setClone] = useState<CloneData | undefined>();
  const [editOf, setEditOf] = useState<number | undefined>();
  const [cloneError, setCloneError] = useState("");
  useEffect(() => {
    // Edit on the page of a run saved for later: /runs?edit=<id> opens it filled in, with its own name.
    const editId = params.get("edit");
    const cloneId = params.get("clone") ?? editId;
    if (!cloneId) return;
    setParams({}, { replace: true }); // a reload does not open it again
    api<CloneData>(`/runs/${cloneId}/clone${editId ? "?edit=true" : ""}`).then(
      (data) => {
        setClone(data);
        setEditOf(editId ? Number(editId) : undefined);
        setCreating(true);
      },
      (e) => setCloneError(e.message),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the address changes; setParams is new on every render
  }, [params]);
  const closeForm = () => {
    setCreating(false);
    setClone(undefined);
    setEditOf(undefined);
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
      agent_id: null,
      ...form.data,
      suite_changed: false,
      missing_endpoints: [],
    });
    setFormKey((k) => k + 1);
    setCreating(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per navigation; its state comes with the same key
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
      className: "select-col",
      render: (row) => {
        const ticked = idsOf(row).filter((id) => selected.includes(id)).length;
        const all = ticked === idsOf(row).length;
        return (
          <input
            type="checkbox"
            checked={all}
            // A set with some of its runs ticked shows a dash; a click then ticks all of them.
            ref={(box) => {
              if (box) box.indeterminate = ticked > 0 && !all;
            }}
            onChange={() => toggle(row)}
            aria-label={`Select ${row.isChild ? row.variant : row.name}`}
          />
        );
      },
    },
    idColumn<RunRow>({
      value: (row) => (row.children ? row.children[0].id : row.id),
      filterText: (row) => idsOf(row).join(" "),
      render: (row) => (row.children ? `${row.children[0].id}–${row.children[row.children.length - 1].id}` : row.id),
    }),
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
          {waitReason(run) && (
            <div className="muted small clip-text" title={waitReason(run)}>
              {waitReason(run)}
            </div>
          )}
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
      pick: "shown",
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
    {
      key: "suite",
      label: "Suite",
      value: (r) => r.suite_name,
      wrap: true,
      pick: "shown",
      // Opens the suite in Test suites (a deleted suite has no id: plain text).
      render: (r) =>
        r.suite_id ? (
          <Link to={`/suites?suite=${r.suite_id}`} onClick={(e) => e.stopPropagation()}>
            {r.suite_name}
          </Link>
        ) : (
          r.suite_name
        ),
    },
    {
      key: "load_type",
      label: "Load type",
      value: (r) => loadTypeLabel(r),
      className: "load-col",
      pick: "shown",
      render: (r) => (
        <>
          {isCacheTest(r) ? "KV cache filling" : "Concurrency"}
          {loadModeName(r) && (
            <div className="muted small load-mode" title={loadModeName(r)}>
              {loadModeName(r)}
            </div>
          )}
        </>
      ),
    },
    {
      key: "engine",
      label: "Engine",
      value: (r) => shortEngineName(r.engine_label),
      filterText: (r) => r.engine_label,
      pick: "shown",
    },
    { key: "agent", label: "Agent", value: (r) => r.agent_name || "–", pick: "hidden" },
    {
      key: "peak",
      label: "Peak tok/s",
      num: true,
      className: "min-num",
      pick: "hidden",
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
      pick: "hidden",
      value: (r) => r.headline?.ttft_ms_p50 ?? null,
      render: (r) => (r.headline ? `${fmt(r.headline.ttft_ms_p50)} ms` : "–"),
    },
    {
      key: "started_at",
      label: "Date run",
      value: (r) => r.started_at ?? null,
      filterText: (r) => fmtDate(r.started_at, "compact"),
      pick: "shown",
      render: (r) =>
        r.started_at ? (
          <>
            <span title={fmtDate(r.started_at)}>{fmtDate(r.started_at, "compact")}</span>
            <div className="muted small">took {fmtDuration(r.started_at, r.finished_at)}</div>
          </>
        ) : (
          "–"
        ),
    },
    {
      key: "created_at",
      label: "Date created",
      value: (r) => r.created_at,
      filterText: (r) => fmtDate(r.created_at, "compact"),
      pick: "shown",
      render: (r) => <span title={fmtDate(r.created_at)}>{fmtDate(r.created_at, "compact")}</span>,
    },
    { key: "created_by", label: "Created by", value: (r) => r.created_by, pick: "shown" },
  ];
  const canCompare = selected.length >= 2 && selected.length <= 8;
  const compareLabel = `Compare${selected.length > 0 ? ` (${selected.length})` : ""}`;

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
          {canCompare ? (
            <Button variant="outline" onClick={() => navigate(`/compare?ids=${selected.join(",")}`)}>
              {compareLabel}
            </Button>
          ) : (
            <HoverTip text="Tick 2 to 8 runs to compare them" className="inline-flex">
              <Button variant="outline" disabled>
                {compareLabel}
              </Button>
            </HoverTip>
          )}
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
          {can(user, "tester") && <Button onClick={() => setCreating(true)}>New run</Button>}
        </div>
      </div>
      <ErrorBox error={error || cloneError} />
      {upcoming.length > 0 && (
        <div className="alert info mb-12">
          <b>
            {upcoming.length} planned test{upcoming.length === 1 ? "" : "s"}.
          </b>{" "}
          Next: “{upcoming[0].name}” at {fmtDate(upcoming[0].run_at, "minutes")}.{" "}
          <Link to="/planned">See planned tests</Link>
        </div>
      )}
      {data && <RunsOverview runs={data} />}
      <div className="card flush">
        {rows && (
          <DataTable
            rows={rows}
            columns={columns}
            rowKey={(r) => r.key}
            defaultSort={{ key: "id", desc: true }}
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
          isAdmin={can(user, "admin")}
          onClose={closeForm}
          onPlanned={() => navigate("/planned")}
          clone={clone}
          editOf={editOf}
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
