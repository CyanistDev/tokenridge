// Planned tests: suites scheduled to start later, once or repeating.
import { FormEvent, useState } from "react";
import { Link } from "react-router";
import { api, can } from "../api";
import { fmtDate } from "../format";
import { PlannedTest, User } from "../types";
import {
  CharCount,
  Column,
  DataTable,
  ErrorBox,
  Field,
  MassDelete,
  Modal,
  useAction,
  useDialog,
  useLoad,
} from "../components";
import { NAME_MAX } from "../constants";
import { defaultStartTime, Repeat, REPEAT_LABELS, RepeatPicker, toLocalInput } from "../components/RepeatPicker";
import { useAiPage } from "../ai";
import { Button } from "@/components/ui/button";

/** Edit window: the name, a new start time and repeat. The suite and endpoints stay as planned. */
function EditTimes({ test, onClose, onSaved }: { test: PlannedTest; onClose: () => void; onSaved: () => void }) {
  // A start time that passed (a finished or paused test) is replaced by a new default one.
  const [name, setName] = useState(test.name);
  const [startAt, setStartAt] = useState(() =>
    new Date(test.run_at) > new Date() ? toLocalInput(new Date(test.run_at)) : defaultStartTime(),
  );
  const [repeat, setRepeat] = useState<Repeat>(test.repeat);
  const [cron, setCron] = useState(test.repeat === "custom" ? test.cron : "");
  const action = useAction();
  async function submit(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(() =>
      api(`/schedules/${test.id}`, "PUT", { name, run_at: new Date(startAt).toISOString(), repeat, cron }),
    );
    if (ok) onSaved();
  }
  return (
    <Modal title={`Edit "${test.name}"`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <ErrorBox error={action.error} />
        <div className="muted small">
          Change its name, when it starts and how it repeats. Saving plans it again (also a paused or finished test);
          the suite and endpoints stay. Runs it already started keep their names.
        </div>
        <div className="form-grid">
          <Field label="Name" hint={<CharCount value={name} max={NAME_MAX} />} full>
            <input value={name} onChange={(e) => setName(e.target.value)} maxLength={NAME_MAX} required />
          </Field>
          <RepeatPicker
            startAt={startAt}
            onStartAt={setStartAt}
            repeat={repeat}
            onRepeat={setRepeat}
            cron={cron}
            onCron={setCron}
          />
        </div>
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button>Save</Button>
        </div>
      </form>
    </Modal>
  );
}

/** "in 2 h 5 min" / "in 3 days" for a time in the future. */
function timeUntil(iso: string): string {
  const minutes = Math.round((new Date(iso).getTime() - Date.now()) / 60000);
  if (minutes <= 0) return "starting now";
  if (minutes < 60) return `in ${minutes} min`;
  if (minutes < 60 * 48) return `in ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  return `in ${Math.round(minutes / 1440)} days`;
}

export function PlannedPage({ user }: { user: User }) {
  // Refreshed every 10 seconds so "in 5 min" and the last-run links stay current.
  const { data, error, reload, setError } = useLoad(() => api<PlannedTest[]>("/schedules"), [], 10000);
  useAiPage("Planned tests");
  const dialog = useDialog();
  const canEdit = can(user, "tester");
  // Testers delete only the planned tests they made; admins delete any.
  const canDelete = (test: PlannedTest) => can(user, "admin") || test.created_by === user.username;
  const [ticked, setTicked] = useState<Set<string | number>>(new Set()); // rows ticked for Delete selected
  const [editing, setEditing] = useState<PlannedTest | null>(null);
  const upcoming = (data ?? []).filter((p) => p.enabled);
  const others = (data ?? []).filter((p) => !p.enabled);

  async function setEnabled(test: PlannedTest, enabled: boolean) {
    try {
      await api(`/schedules/${test.id}`, "PATCH", { enabled });
      reload();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function remove(test: PlannedTest) {
    const yes = await dialog.confirm({
      title: "Delete this planned test?",
      message: `"${test.name}" will not start any more. Runs it already produced are kept.`,
      confirmLabel: "Delete",
      danger: true,
    });
    if (!yes) return;
    try {
      await api(`/schedules/${test.id}`, "DELETE");
      reload();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const table = (rows: PlannedTest[], isUpcoming: boolean) => {
    const columns: Column<PlannedTest>[] = [
      {
        key: "name",
        label: "Test",
        value: (p) => p.name,
        filterText: (p) => `${p.name} ${p.created_by} ${p.notes} ${p.endpoint_names.join(" ")}`,
        wrap: true,
        render: (p) => (
          <>
            <b>{p.name}</b>
            <div className="muted small clip-text" title={p.notes || undefined}>
              planned by {p.created_by}
              {p.notes && ` · ${p.notes}`}
            </div>
          </>
        ),
      },
      isUpcoming
        ? {
            key: "run_at",
            label: "Next start",
            value: (p) => p.run_at,
            filterText: (p) => fmtDate(p.run_at, "minutes"),
            className: "error-cell",
            render: (p) => (
              <>
                {fmtDate(p.run_at, "minutes")}
                <div className="muted small">{timeUntil(p.run_at)}</div>
              </>
            ),
          }
        : {
            key: "state",
            label: "Status",
            value: (p) => p.state,
            filterText: (p) => `${p.state} ${p.last_error ?? ""}`,
            className: "error-cell",
            render: (p) => (
              <>
                <span
                  className={
                    "badge " +
                    (p.state === "failed"
                      ? "failed"
                      : p.state === "done"
                        ? "completed"
                        : p.state === "skipped"
                          ? "warn"
                          : "")
                  }
                >
                  {p.state}
                </span>
                {/* Red only for a real failure; "Skipped: ..." is a choice made in Settings, so it is plain. */}
                {p.last_error && (
                  <div
                    className={"small" + (p.state === "failed" ? "" : " muted")}
                    style={p.state === "failed" ? { color: "var(--critical)" } : undefined}
                  >
                    {p.last_error}
                  </div>
                )}
              </>
            ),
          },
      {
        key: "repeat",
        label: "Repeats",
        value: (p) => REPEAT_LABELS[p.repeat],
        filterText: (p) => `${REPEAT_LABELS[p.repeat]} ${p.cron}`,
        render: (p) => (
          <>
            {REPEAT_LABELS[p.repeat]}
            {p.cron && (
              <div className="muted small mono" title="Cron expression, in UTC">
                {p.cron} (<b>UTC</b>)
              </div>
            )}
          </>
        ),
      },
      { key: "suite", label: "Suite", value: (p) => p.suite_name, wrap: true },
      {
        key: "endpoints",
        label: "Endpoints",
        value: (p) => p.endpoint_names.join(", ") || null,
        wrap: true,
        render: (p) => (
          <>
            {p.endpoint_names.join(", ") || "–"}
            {p.missing_endpoints > 0 && <span className="badge warn ml-6">⚠ {p.missing_endpoints} deleted</span>}
          </>
        ),
      },
      { key: "agent", label: "Agent", value: (p) => p.agent_name || "—", wrap: true },
      {
        key: "last_run_at",
        label: "Last started",
        value: (p) => p.last_run_at,
        filterText: (p) =>
          `${p.last_run_at ? fmtDate(p.last_run_at) : "not yet"} ${p.last_run_ids.map((id) => "#" + id).join(" ")}`,
        render: (p) => (
          <>
            {p.last_run_at ? fmtDate(p.last_run_at) : <span className="muted">not yet</span>}
            {p.last_run_ids.length > 0 && (
              <div className="small">
                {p.last_run_ids.map((id) => (
                  <Link key={id} to={`/runs/${id}`} className="mr-8">
                    run #{id}
                  </Link>
                ))}
              </div>
            )}
          </>
        ),
      },
      {
        key: "actions",
        label: "",
        value: () => null,
        noFilter: true,
        noSort: true,
        className: "actions-col", // stays visible at the right edge
        render: (p) =>
          canEdit && (
            <div className="row justify-end">
              <Button variant="outline" onClick={() => setEditing(p)}>
                Edit
              </Button>
              {p.enabled && (
                <Button variant="outline" onClick={() => setEnabled(p, false)}>
                  Pause
                </Button>
              )}
              {!p.enabled && p.state === "paused" && (
                <Button variant="outline" onClick={() => setEnabled(p, true)}>
                  Resume
                </Button>
              )}
              {canDelete(p) && (
                <Button variant="danger" onClick={() => remove(p)}>
                  Delete
                </Button>
              )}
            </div>
          ),
      },
    ];
    return (
      <div className="card flush">
        <DataTable
          rows={rows}
          columns={columns}
          rowKey={(p) => p.id}
          storageKey={isUpcoming ? "planned" : "planned-finished"}
          selection={canEdit ? { selected: ticked, onChange: setTicked } : undefined}
          defaultSort={isUpcoming ? { key: "run_at", desc: false } : { key: "last_run_at", desc: true }}
        />
      </div>
    );
  };

  return (
    <>
      {dialog.node}
      {editing && (
        <EditTimes
          test={editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            reload();
          }}
        />
      )}
      <div className="page-head">
        <div>
          <h1>Planned tests</h1>
          <div className="muted">
            Tests that will start by themselves at a later time. Plan one with <b>New run → Start later</b> on the Runs
            page.
          </div>
        </div>
        <div className="row">
          {canEdit && (data?.length ?? 0) > 0 && (
            <MassDelete
              what="planned test"
              items={(data ?? [])
                .filter((x) => ticked.has(x.id) && canDelete(x))
                .map((x) => ({ id: x.id, label: `#${x.id}-${x.name}` }))}
              remove={(id) => api(`/schedules/${id}`, "DELETE")}
              onDone={() => {
                setTicked(new Set());
                reload();
              }}
            />
          )}
        </div>
      </div>
      <div className="stack">
        <ErrorBox error={error} />
        {data && upcoming.length === 0 && (
          <div className="card empty">
            Nothing is planned.{canEdit && " Use New run → Start later on the Runs page."}
          </div>
        )}
        {upcoming.length > 0 && table(upcoming, true)}
        {others.length > 0 && (
          <>
            <h2 style={{ margin: "6px 0 -4px" }}>Finished and paused</h2>
            {table(others, false)}
          </>
        )}
      </div>
    </>
  );
}
