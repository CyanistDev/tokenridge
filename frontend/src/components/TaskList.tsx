// The task part of the New run window:
// - "Endpoints" with its "+ Add endpoint…" dropdown: each endpoint added is one run. The same endpoint
//   can be added several times; its ⚙ opens the name and kwargs (request fields), e.g. thinking off and on.
//   Tasks are moved by dragging the ☰ handle on the left (dnd-kit; keyboard: Space, ↑ / ↓, Space).
// - "Other tasks" with its "+ Add task…" dropdown: "Pause" (the set waits for Continue), kubectl, helm,
//   curl and bash tasks (see ToolTaskPanel).
// - "Tasks": everything added, in the order it runs. Every task can be turned off, moved, set up (⚙)
//   and deleted with small icon buttons (their text is the hover title).
import { ReactNode } from "react";
import {
  closestCenter,
  DndContext,
  DragEndEvent,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import { restrictToParentElement, restrictToVerticalAxis } from "@dnd-kit/modifiers";
import {
  arrayMove,
  SortableContext,
  sortableKeyboardCoordinates,
  useSortable,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { api } from "../api";
import { LABEL_MAX } from "../constants";
import { REQUEST_FIELDS_WARNING, TASK_LIMIT_TEXT, TOOL_TASK_TEXT } from "../texts";
import { Endpoint, PauseSettings, RunEntry, ToolName, ToolTask } from "../types";
import { CharCount, NumberInput } from "./FormFields";
import { CopyButton } from "./CommandText";
import { Info } from "./Info";
import { SearchSelect } from "./SearchSelect";
import { isKubectlApply, TaskNameNote, ToolTaskPanel } from "./ToolTaskPanel";
import { useLoad } from "./useLoad";

const TOOLS: ToolName[] = ["kubectl", "helm", "curl", "bash"];
const isTool = (kind: string): kind is ToolName => (TOOLS as string[]).includes(kind);
const TOOL_DETAIL: Record<ToolName, string> = {
  kubectl: "e.g. restart a deployment or apply YAML",
  helm: "e.g. upgrade a release with other values",
  curl: "call an http(s) address",
  bash: "run a script on the agent (see the warning)",
};

/** One task being edited. kind "endpoint" = one run (kwargs stay text until the form is sent);
 *  kind "pause" = the set waits for Continue here, at most `minutes`; kind "kubectl" / "helm" / "curl" =
 *  the agent runs that command (time limit `minutes`). enabled = off tasks are skipped. */
export type EntryRow = {
  key: number;
  kind: "endpoint" | "pause" | ToolName;
  enabled: boolean;
  open: boolean;
  endpointId: number;
  name: string;
  fields: string; // endpoint tasks
  minutes?: number; // pause tasks: the wait for Continue; tool tasks: the time limit (not set = the default)
  continueOnFailure?: boolean; // endpoint and tool tasks: the set goes on if it fails
  giveUp?: number; // endpoint tasks: minutes to keep trying the endpoint; not set = the default
  line?: string; // tool tasks: the command line after the tool's name
  kubeconfigId?: number | null; // kubectl, helm
  values?: string; // helm
  skipCert?: boolean; // curl
};

/** A tool task of the API as a row of the list (Clone). */
function toolRow(task: ToolTask): EntryRow {
  return {
    key: nextKey++,
    kind: task.tool,
    enabled: true,
    open: false,
    endpointId: 0,
    name: task.name ?? "",
    fields: "",
    minutes: task.minutes ?? undefined,
    continueOnFailure: task.continue_on_failure,
    line: task.line,
    kubeconfigId: task.kubeconfig_id,
    values: task.values,
    skipCert: task.skip_cert_check,
  };
}

/** A tool row as the API wants it. */
function toolTask(row: EntryRow & { kind: ToolName }, name: string): ToolTask {
  return {
    tool: row.kind,
    line: (row.line ?? "").trim(),
    kubeconfig_id: row.kind === "curl" ? null : (row.kubeconfigId ?? null), // bash: optional
    values: row.kind === "helm" || isKubectlApply(row) ? (row.values ?? "") : "",
    minutes: row.minutes ?? null,
    skip_cert_check: row.kind === "curl" && !!row.skipCert,
    continue_on_failure: !!row.continueOnFailure,
    name,
  };
}

/** Examples shown in the kwargs panel, to look at and copy. */
const EXAMPLES = [
  {
    label: "Thinking off",
    hint: "Qwen3, DeepSeek V3.1",
    text: '{"chat_template_kwargs": {"enable_thinking": false, "thinking": false}}',
  },
  { label: "Thinking level", hint: "gpt-oss: low, medium or high", text: '{"reasoning_effort": "high"}' },
];

export const MAX_ENTRIES = 8; // endpoint tasks (Compare shows up to 8 runs)
const MAX_OTHER_TASKS = 20; // pauses (at most one between two runs) and kubectl / helm / curl tasks
const PAUSE_MINUTES_MAX = 100000; // with no longest custom task time (the API's limit)
let nextKey = 1;

/** The other way round, for Clone: entries of a run set -> tasks (the tool tasks before each run, the
 *  run, the tool tasks after it, then its pause). */
export function entriesToRows(entries: RunEntry[]): EntryRow[] {
  return entries.flatMap((entry, index) => {
    const before = (entry.tasks_before ?? []).map(toolRow);
    const after = (entry.tasks_after ?? []).map(toolRow);
    const fields = entry.fields && Object.keys(entry.fields).length ? JSON.stringify(entry.fields) : "";
    const run: EntryRow = {
      key: nextKey++,
      kind: "endpoint",
      enabled: true,
      open: false,
      endpointId: entry.endpoint_id,
      name: entry.name,
      fields,
      continueOnFailure: !!entry.continue_on_failure,
      giveUp: entry.give_up_minutes ?? undefined,
    };
    const last = index === entries.length - 1;
    if (!entry.pause_after || last) return [...before, run, ...after];
    const pause: EntryRow = {
      key: nextKey++,
      kind: "pause",
      enabled: true,
      open: false,
      endpointId: 0,
      name: entry.pause_name ?? "",
      fields: "",
      minutes: entry.pause_minutes ?? undefined,
    };
    return [...before, run, ...after, pause];
  });
}

/** The name a task starts with when its ⚙ is opened (prefilled, editable):
 *  the endpoint's name (cut to the label length), "Pause", or the tool's name. Left as it is, it
 *  counts as no name, so the run keeps its automatic label (endpoint and kwargs). */
export function defaultTaskName(row: EntryRow, endpoints: Endpoint[]): string {
  if (row.kind === "pause") return "Pause";
  if (isTool(row.kind)) return row.kind;
  return (endpoints.find((e) => e.id === row.endpointId)?.name ?? "").slice(0, LABEL_MAX);
}
/** The task's own name, or "" when it is empty or still the prefilled one. */
const ownName = (row: EntryRow, endpoints: Endpoint[]) => {
  const name = row.name.trim();
  return name === defaultTaskName(row, endpoints) ? "" : name;
};

/** Why a pause cannot work where it is (it is then skipped), or "" when it is fine.
 *  A pause needs a run before it and a run after it, and only one pause between two runs. */
export function pauseProblem(rows: EntryRow[], key: number): string {
  // Tool tasks between them do not count: they run with the run before or after the pause.
  const active = rows.filter((r) => r.enabled && !isTool(r.kind));
  const index = active.findIndex((r) => r.key === key);
  if (index < 0) return "";
  const before = active[index - 1];
  if (!before) return "Needs a run before it";
  if (before.kind === "pause") return "Follows another pause";
  if (!active.slice(index + 1).some((r) => r.kind === "endpoint")) return "Needs a run after it";
  return "";
}

/** Why a tool task cannot be sent as it is, or "". */
function toolProblem(row: EntryRow, title: string): string {
  if (!(row.line ?? "").trim()) return `Write the ${row.kind === "bash" ? "script" : "command"} of "${title}".`;
  if ((row.kind === "kubectl" || row.kind === "helm") && row.kubeconfigId == null)
    return `Pick a kubeconfig for "${title}".`;
  return "";
}

/** Turn the tasks into entries for the API (one per endpoint task that is on), or return an error text.
 *  A pause becomes "pause after" (with its minutes) on the run before it. A tool task right after a run
 *  (before any pause) runs after that run; after a pause, or before the first run, it runs before the
 *  next run. */
export function parseEntries(rows: EntryRow[], endpoints: Endpoint[]): RunEntry[] | string {
  const entries: RunEntry[] = [];
  let waiting: ToolTask[] = []; // tool tasks for the next run
  let afterLastRun = false; // no pause since the last run: tool tasks go after it
  for (const row of rows.filter((r) => r.enabled)) {
    if (isTool(row.kind)) {
      const name = ownName(row, endpoints);
      const problem = toolProblem(row, name || row.kind);
      if (problem) return problem;
      const task = toolTask({ ...row, kind: row.kind }, name);
      if (afterLastRun)
        entries[entries.length - 1].tasks_after = [...(entries[entries.length - 1].tasks_after ?? []), task];
      else waiting = [...waiting, task];
      continue;
    }
    if (row.kind === "pause") {
      if (!pauseProblem(rows, row.key)) {
        entries[entries.length - 1].pause_after = true;
        entries[entries.length - 1].pause_minutes = row.minutes;
        entries[entries.length - 1].pause_name = ownName(row, endpoints);
        afterLastRun = false;
      }
      continue;
    }
    const title = ownName(row, endpoints) || endpoints.find((e) => e.id === row.endpointId)?.name || "an endpoint";
    let fields: unknown;
    try {
      fields = JSON.parse(row.fields.trim() || "{}");
    } catch {
      return `Kwargs of "${title}" are not valid JSON, for example {"top_p": 0.9}.`;
    }
    if (typeof fields !== "object" || fields === null || Array.isArray(fields))
      return `Kwargs of "${title}" must be a JSON object in { }.`;
    entries.push({
      endpoint_id: row.endpointId,
      name: ownName(row, endpoints),
      fields: fields as Record<string, unknown>,
      continue_on_failure: !!row.continueOnFailure,
      give_up_minutes: row.giveUp ?? null,
      tasks_before: waiting,
      tasks_after: [],
    });
    waiting = [];
    afterLastRun = true;
  }
  if (entries.length === 0) return "Add at least one endpoint (and turn it on).";
  // Tool tasks after a pause at the very end: they run after the last run.
  if (waiting.length) {
    const last = entries[entries.length - 1];
    last.tasks_after = [...(last.tasks_after ?? []), ...waiting];
  }
  return entries;
}

export function TaskList({
  endpoints,
  rows,
  onChange,
  isAdmin,
}: {
  endpoints: Endpoint[];
  rows: EntryRow[];
  onChange: (rows: EntryRow[]) => void;
  isAdmin: boolean;
}) {
  const pauses = useLoad(() => api<PauseSettings>("/settings/pauses"), []);
  // The longest custom task time (Settings -> Tasks); 0 = no limit, then a new pause starts at 60.
  const longest = pauses.data?.max_wait_minutes ?? 60;
  const pauseCap = longest || PAUSE_MINUTES_MAX;
  const pauseStart = longest || 60;
  const defaultMinutes = pauses.data?.give_up_minutes ?? 2;
  const giveUpCap = pauses.data?.max_run_minutes || PAUSE_MINUTES_MAX; // a run may not take longer than this
  const then = pauses.data?.when_over === "cancel" ? "the rest of the set is cancelled" : "the set continues by itself";
  const set = (key: number, change: Partial<EntryRow>) =>
    onChange(rows.map((row) => (row.key === key ? { ...row, ...change } : row)));
  const endpointCount = rows.filter((r) => r.kind === "endpoint").length;
  const otherCount = rows.length - endpointCount;

  // Adding: an endpoint run, or a pause (its wait starts at the longest one allowed).
  const addEndpoint = (endpointId: number) =>
    onChange([
      ...rows,
      { key: nextKey++, kind: "endpoint", enabled: true, open: false, endpointId, name: "", fields: "" },
    ]);
  const kubeconfigs = useLoad(() => api<{ id: number; name: string }[]>("/kubeconfigs/names"), []);
  // kubectl / helm / curl tasks and bash tasks: admins, and testers only when Settings -> Tasks allows
  // each (default off). Testers still see them, struck through (the app refuses them too).
  const bashOff = !pauses.data?.bash_enabled; // Settings -> Tasks -> Enable bash tasks: off = nobody
  const locked = (tool: ToolName) =>
    (tool === "bash" && bashOff) ||
    (!isAdmin && !(tool === "bash" ? pauses.data?.testers_use_bash : pauses.data?.testers_use_tools));
  const lockedReason = (tool: ToolName) =>
    tool === "bash" && bashOff
      ? "turned off (an admin can turn bash tasks on in Settings → Tasks)"
      : "admins only (an admin can allow testers in Settings → Tasks)";
  const addTask = (kind: string) => {
    if (kind === "pause")
      onChange([
        ...rows,
        {
          key: nextKey++,
          kind: "pause",
          enabled: true,
          open: false,
          endpointId: 0,
          name: "",
          fields: "",
          minutes: pauseStart,
        },
      ]);
    // A tool task opens its ⚙ at once: it needs a command (and kubectl / helm a kubeconfig).
    if (isTool(kind)) {
      const onlyKubeconfig = kubeconfigs.data?.length === 1 ? kubeconfigs.data[0].id : null;
      onChange([
        ...rows,
        {
          key: nextKey++,
          kind,
          enabled: true,
          open: true,
          endpointId: 0,
          name: kind,
          fields: "",
          line: "",
          kubeconfigId: kind === "kubectl" || kind === "helm" ? onlyKubeconfig : null,
        },
      ]);
    }
  };
  // Moving: drag the ☰ handle (dnd-kit, the usual React library for sortable lists): the other
  // tasks slide aside while dragging, so where it shows is where it lands. Keyboard: Space on the
  // handle picks the task up, ↑ / ↓ move it, Space drops it.
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    const from = rows.findIndex((r) => r.key === active.id),
      to = rows.findIndex((r) => r.key === over.id);
    onChange(arrayMove(rows, from, to));
  };

  return (
    <div className="full stack task-picker">
      {/* 1. Box "Add tasks": each dropdown sits next to its label. */}
      <fieldset className="engine-options stack-tight">
        <legend>Add tasks</legend>
        <div className="task-adder">
          <span className="field-label">Endpoints</span>
          <Info
            text={
              "Each endpoint you add is one run of the suite.\nAdd the same endpoint again to run it with other kwargs (⚙ in the task list)."
            }
          />
          {/* An "add" picker: it stays empty; picking adds the endpoint to the task list. */}
          <SearchSelect
            ariaLabel="Add endpoint"
            value={null}
            disabled={endpointCount >= MAX_ENTRIES || endpoints.length === 0}
            title={
              endpointCount >= MAX_ENTRIES
                ? `At most ${MAX_ENTRIES} runs (Compare shows up to ${MAX_ENTRIES})`
                : undefined
            }
            placeholder={endpointCount >= MAX_ENTRIES ? `At most ${MAX_ENTRIES} endpoints` : "+ Add endpoint…"}
            onChange={(id: number) => addEndpoint(id)}
            options={endpoints.map((e) => ({
              value: e.id,
              label: e.name,
              disabled: !e.model,
              detail: e.model
                ? e.model.length > 80
                  ? e.model.slice(0, 80) + "…"
                  : e.model
                : "no model set: add one on the Endpoints page",
            }))}
          />
        </div>
        {endpoints.length === 0 && (
          <div className="alert info">No endpoints yet. Add one on the Endpoints page first.</div>
        )}
        <div className="task-adder">
          <span className="field-label">Other tasks</span>
          <Info
            text={`${TOOL_TASK_TEXT.kinds}\nA pause waits ${longest ? `at most ${longest} minutes (Settings → Tasks)` : "as long as its own wait"}, then ${then}.\n${TOOL_TASK_TEXT.order}`}
          />
          <SearchSelect
            ariaLabel="Add task"
            value={null}
            disabled={otherCount >= MAX_OTHER_TASKS}
            onChange={(kind: string) => addTask(kind)}
            placeholder={otherCount >= MAX_OTHER_TASKS ? `At most ${MAX_OTHER_TASKS} other tasks` : "+ Add task…"}
            options={[
              { value: "pause", label: "⏸ Pause", detail: "wait for Continue" },
              ...TOOLS.map((tool) => ({
                value: tool,
                label: tool,
                disabled: locked(tool),
                struck: locked(tool),
                detail: locked(tool) ? lockedReason(tool) : TOOL_DETAIL[tool],
              })),
            ]}
          />
        </div>
      </fieldset>

      {/* 2. Box "Task list": the tasks, in the order they run. */}
      <fieldset className="engine-options stack-tight">
        <legend>
          Task list
          <Info text="Everything added, in the order it runs." content={<TasksHelp />} />
        </legend>
        {rows.length === 0 && <div className="muted small">No tasks yet. Add an endpoint above.</div>}
        <DndContext
          sensors={sensors}
          collisionDetection={closestCenter}
          modifiers={[restrictToVerticalAxis, restrictToParentElement]}
          onDragEnd={onDragEnd}
        >
          <SortableContext items={rows.map((r) => r.key)} strategy={verticalListSortingStrategy}>
            <div className="entry-list">
              {rows.map((row, index) => {
                const endpoint = row.kind === "endpoint" ? endpoints.find((e) => e.id === row.endpointId) : undefined;
                const named = ownName(row, endpoints);
                const originalName = endpoint?.name ?? "(deleted endpoint)";
                const taskName = row.kind === "endpoint" ? originalName : row.kind === "pause" ? "Pause" : row.kind;
                // A task's own name takes the place of its task name; hovering it shows the task name.
                const nameTitle = named ? `Task name: ${taskName}` : undefined;
                const custom = row.kind === "endpoint" && (named || row.fields.trim());
                const problem = row.kind === "pause" && row.enabled ? pauseProblem(rows, row.key) : "";
                return (
                  <SortableTask key={row.key} id={row.key} className={"entry" + (row.enabled ? "" : " is-off")}>
                    {(handle) => (
                      <>
                        <div className="entry-line">
                          {handle}
                          <span className="task-number">{index + 1}.</span>
                          {/* The type icon comes first, whatever name the task has. */}
                          <TaskIcon kind={isTool(row.kind) ? "tool" : row.kind} />
                          <span className="entry-text">
                            {isTool(row.kind) ? (
                              <>
                                <b title={nameTitle}>{named || row.kind}</b>{" "}
                                <span
                                  className="muted mono small entry-command"
                                  title={`${row.kind} ${row.line ?? ""}`}
                                >
                                  {named ? `${row.kind} ` : ""}
                                  {row.line || (row.kind === "bash" ? "no script yet" : "no command yet")}
                                </span>
                              </>
                            ) : row.kind === "endpoint" ? (
                              <>
                                <b title={nameTitle}>{named || originalName}</b>{" "}
                                <span className="muted mono small">{endpoint?.model}</span>
                                {custom && !named && <span className="badge ml-6">custom kwargs</span>}
                                {endpoint && !endpoint.tls_verify && (
                                  <span className="badge warn ml-6">⚠ TLS not verified</span>
                                )}
                              </>
                            ) : (
                              <>
                                <b title={nameTitle}>{named || "Pause"}</b>{" "}
                                <span className="muted small">
                                  waits up to {row.minutes ?? longest} min for Continue
                                </span>
                              </>
                            )}
                            {problem && (
                              <span className="badge warn ml-6" title="This pause is skipped">
                                ⚠ {problem}
                              </span>
                            )}
                          </span>
                          {/* Icon buttons only; the hover title says what each does. */}
                          <button
                            type="button"
                            className={"icon-btn ban-btn" + (row.enabled ? "" : " is-banned")}
                            aria-pressed={!row.enabled}
                            onClick={() => set(row.key, { enabled: !row.enabled })}
                            title={row.enabled ? "Disable" : "Enable"}
                            aria-label={row.enabled ? "Disable" : "Enable"}
                          >
                            <BanIcon />
                          </button>
                          <button
                            type="button"
                            className={"icon-btn" + (row.open ? " active" : "")}
                            onClick={() =>
                              set(row.key, {
                                open: !row.open,
                                // Opening: an empty name starts as the original one, ready to edit.
                                ...(!row.open && !row.name.trim() ? { name: defaultTaskName(row, endpoints) } : {}),
                              })
                            }
                            aria-expanded={row.open}
                            title="Settings"
                            aria-label="Settings"
                          >
                            ⚙
                          </button>
                          <button
                            type="button"
                            className="icon-btn danger"
                            onClick={() => onChange(rows.filter((r) => r.key !== row.key))}
                            title="Delete"
                            aria-label="Delete"
                          >
                            🗑
                          </button>
                        </div>
                        {row.open && row.kind === "endpoint" && (
                          <div className="entry-panel">
                            <TaskNameNote name={originalName} />
                            <label className="small" htmlFor={`entry-name-${row.key}`}>
                              Name <span className="muted">(optional)</span>
                            </label>
                            <div className="stack-tight">
                              {/* box and its count share the grid's second column */}
                              <input
                                id={`entry-name-${row.key}`}
                                value={row.name}
                                onChange={(e) => set(row.key, { name: e.target.value })}
                                placeholder="e.g. Thinking off. Empty or unchanged: made from the kwargs"
                                maxLength={LABEL_MAX}
                              />
                              <CharCount value={row.name} max={LABEL_MAX} />
                            </div>
                            <label className="small" htmlFor={`entry-fields-${row.key}`}>
                              Kwargs (JSON)
                              <Info
                                text={`Added to every request of this run, after the suite's extra request fields.\n${REQUEST_FIELDS_WARNING}`}
                              />
                            </label>
                            <textarea
                              id={`entry-fields-${row.key}`}
                              className="mono"
                              rows={2}
                              value={row.fields}
                              onChange={(e) => set(row.key, { fields: e.target.value })}
                              placeholder='{"chat_template_kwargs": {"enable_thinking": false}}'
                            />
                            <div className="entry-examples">
                              {EXAMPLES.map((example) => (
                                <div key={example.label} className="small">
                                  <span className="muted nowrap" title={example.hint}>
                                    {example.label}
                                  </span>
                                  <code className="mono" title={example.text}>
                                    {example.text}
                                  </code>
                                  <CopyButton text={example.text} />
                                </div>
                              ))}
                            </div>
                            <label className="small" htmlFor={`give-up-${row.key}`}>
                              Give up after (minutes) <Info text={TASK_LIMIT_TEXT.giveUp} />
                            </label>
                            <NumberInput
                              id={`give-up-${row.key}`}
                              min={1}
                              max={giveUpCap}
                              value={row.giveUp ?? Math.min(defaultMinutes, giveUpCap)}
                              onChange={(v) => set(row.key, { giveUp: Math.min(Math.max(1, v), giveUpCap) })}
                            />
                            {/* Off (default): if this run fails, e.g. its endpoint cannot be reached, the rest of the set is not run. */}
                            <span className="small">On failure</span>
                            <label className="check small">
                              <input
                                type="checkbox"
                                checked={!!row.continueOnFailure}
                                onChange={(e) => set(row.key, { continueOnFailure: e.target.checked })}
                              />
                              Continue on failure
                            </label>
                          </div>
                        )}
                        {row.open && isTool(row.kind) && (
                          <ToolTaskPanel
                            row={{ ...row, kind: row.kind }}
                            change={(fields) => set(row.key, fields)}
                            kubeconfigs={kubeconfigs.data ?? []}
                            longest={longest}
                            defaultMinutes={defaultMinutes}
                          />
                        )}
                        {row.open && row.kind === "pause" && (
                          <div className="entry-panel">
                            <TaskNameNote name="Pause" />
                            <label className="small" htmlFor={`pause-name-${row.key}`}>
                              Name <span className="muted">(optional)</span>
                            </label>
                            <div className="stack-tight">
                              <input
                                id={`pause-name-${row.key}`}
                                value={row.name}
                                onChange={(e) => set(row.key, { name: e.target.value })}
                                placeholder="e.g. Switch to FP8"
                                maxLength={LABEL_MAX}
                              />
                              <CharCount value={row.name} max={LABEL_MAX} />
                            </div>
                            <label className="small" htmlFor={`pause-minutes-${row.key}`}>
                              Wait (minutes)
                            </label>
                            <div className="stack-tight">
                              <NumberInput
                                id={`pause-minutes-${row.key}`}
                                min={1}
                                max={pauseCap}
                                value={row.minutes ?? pauseStart}
                                onChange={(v) => set(row.key, { minutes: Math.min(Math.max(1, v), pauseCap) })}
                              />
                              <span className="hint">
                                {longest
                                  ? `1 to ${longest} (the longest custom task time, Settings → Tasks).`
                                  : "Any number of minutes (no limit in Settings → Tasks)."}{" "}
                                If nobody presses Continue by then, {then}.
                              </span>
                            </div>
                          </div>
                        )}
                      </>
                    )}
                  </SortableTask>
                );
              })}
            </div>
          </SortableContext>
        </DndContext>
      </fieldset>
    </div>
  );
}

/** One task of the list that can be dragged (dnd-kit). It gives its ☰ handle to the line it draws. */
function SortableTask({
  id,
  className,
  children,
}: {
  id: number;
  className: string;
  children: (handle: ReactNode) => ReactNode;
}) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({
    id,
  });
  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
    position: "relative" as const,
    zIndex: isDragging ? 2 : undefined,
  };
  const handle = (
    <span
      ref={setActivatorNodeRef}
      className="drag-handle"
      {...attributes}
      {...listeners}
      title="Move"
      aria-label="Move"
    >
      ☰
    </span>
  );
  return (
    <div ref={setNodeRef} style={style} className={className + (isDragging ? " dragging" : "")}>
      {children(handle)}
    </div>
  );
}

/** The icon of a task's type, shown first on its line: a server for an endpoint run, a pause sign for a
 *  pause, a prompt (>_) for a kubectl / helm / curl task. */
export function TaskIcon({ kind }: { kind: "endpoint" | "pause" | "tool" }) {
  if (kind === "tool")
    return (
      <svg
        className="task-icon tool"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-label="Command"
        role="img"
      >
        <rect x="3" y="4" width="18" height="16" rx="2" />
        <polyline points="7 9 10 12 7 15" />
        <line x1="12" y1="15" x2="17" y2="15" />
      </svg>
    );
  return (
    <svg
      className={"task-icon " + kind}
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-label={kind === "pause" ? "Pause" : "Endpoint"}
      role="img"
    >
      {kind === "pause" ? (
        <>
          <rect x="6" y="5" width="4" height="14" rx="1" />
          <rect x="14" y="5" width="4" height="14" rx="1" />
        </>
      ) : (
        <>
          <rect x="3" y="4" width="18" height="7" rx="2" />
          <rect x="3" y="13" width="18" height="7" rx="2" />
          <line x1="7" y1="7.5" x2="7.01" y2="7.5" />
          <line x1="7" y1="16.5" x2="7.01" y2="16.5" />
        </>
      )}
    </svg>
  );
}

/** The ban sign of the Disable button: grey while the task runs, red when disabled. */
function BanIcon() {
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="9" />
      <line x1="5.7" y1="5.7" x2="18.3" y2="18.3" />
    </svg>
  );
}

/** Help of the Tasks list: one bullet per button, the name in bold. */
function TasksHelp() {
  return (
    <>
      <span>Everything above, in the order it runs:</span>
      <ul className="tip-list">
        <li>
          <b>☰ Move:</b> drag to change the order (keyboard: Space, then ↑ / ↓, then Space). A pause goes between two
          runs.
        </li>
        <li>
          <b>⊘ Disable:</b> the task is skipped but stays in the list (the sign turns red).
        </li>
        <li>
          <b>⚙ Settings:</b> a run's name and kwargs, a pause's minutes, a kubectl / helm / curl task's command, or a
          bash task's script.
        </li>
        <li>
          <b>🗑 Delete:</b> remove the task.
        </li>
      </ul>
    </>
  );
}
