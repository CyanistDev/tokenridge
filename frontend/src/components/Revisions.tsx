// Revisions of a test suite, prompt set or system prompt: a button for its window, and the window itself
// (every saved state, what changed, who, when, and the runs that used it), the details of one revision, and
// "Clone" one into the New window (saved only by its Save).
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { ENGINE_LABELS } from "../constants";
import { fmt, fmtDate, loadModeName, loadTypeLabel } from "../format";
import { Button } from "@/components/ui/button";
import { DataTable, type Column } from "./DataTable";
import { Info } from "./Info";
import { Modal } from "./Modal";
import { ErrorBox } from "./Status";
import { useLoad } from "./useLoad";

type Change = { field: string; before: unknown; after: unknown; added?: number; removed?: number };
type Revision = {
  id: number;
  number: number;
  name: string;
  created_by: string;
  created_at: string;
  prompt_count: number;
  changes: Change[];
  runs: { id: number; name: string }[]; // the newest ones
  run_count: number;
};

const REVISIONS_INFO =
  "Every save that changes something keeps a revision. A run uses the revisions as they were when it was made, " +
  "so its prompts and settings never change. Revisions that runs use are kept, and the newest 10 of each item.";

/** The suite window's names for its settings (other settings: their key, in words). */
const FIELD_LABELS: Record<string, string> = {
  name: "Name",
  description: "Description",
  prompts: "Prompts",
  system_prompt: "System prompt",
  pictures: "Pictures",
  engine: "Benchmark engine",
  api_mode: "API",
  load_type: "Load type",
  load_mode: "How long each level runs",
  prompt_source: "Prompts from",
  prompt_set_ids: "Prompt sets",
  system_prompt_source: "System prompt from",
  system_prompt_id: "Saved system prompt",
  system_prompt_name: "Saved system prompt",
  max_tokens: "Max output tokens",
  temperature: "Temperature",
  concurrency_levels: "Concurrency levels to test",
  cache_counts: "Unique prompt counts to test",
  cache_concurrency: "Concurrency",
  requests_per_level: "Requests per level",
  requests_factor: "Requests: multiplier",
  requests_min: "Requests: at least",
  duration_seconds: "Time per level (s)",
  duration_end: "When the time is up",
  repetitions: "Repetitions",
  warmup_requests: "Warm-up requests",
  request_timeout_s: "Request timeout (s)",
  cooldown_s: "Pause between stages (s)",
  extra_body: "Extra request fields (JSON)",
  unique_prompts: "Unique tags before prompts",
  tags_per_level: "New tags at every level",
  tags_per_stream_second: "Tagged prompts per stream per second",
  random_order: "Randomized prompt order",
  "guidellm.warmup_fraction": "Warm-up share",
  "guidellm.cooldown_fraction": "Cool-down share",
  "guidellm.http2": "HTTP/2",
  "aiperf.request_rate": "Request rate limit (req/s)",
  "aiperf.arrival_pattern": "Arrival pattern",
  "aiperf.workers_max": "Max worker processes",
  "aiperf.use_server_token_count": "Token counts from the server",
  "aiperf.tokenizer": "Tokenizer",
  "vllm.enabled": "Server metrics",
  "vllm.interval_s": "Read /metrics every (seconds)",
  "vllm.metrics": "Server metrics to read",
};

const fieldLabel = (field: string) => FIELD_LABELS[field] ?? field.replace(/[._]/g, " ");

const MAX_VALUE_LENGTH = 60; // in the list; the details show the whole value

/** A setting's value in words, cut to `max` characters. */
function valueText(field: string, value: unknown, max = MAX_VALUE_LENGTH): string {
  let text: string;
  if (field === "engine" && typeof value === "string") text = ENGINE_LABELS[value] ?? value;
  else if (field === "load_type" && typeof value === "string") text = loadTypeLabel({ load_type: value });
  else if (field === "load_mode" && typeof value === "string") text = loadModeName({ load_mode: value }) || value;
  else if (value === null || value === undefined || value === "") text = "–";
  else if (typeof value === "boolean") text = value ? "On" : "Off";
  else if (Array.isArray(value)) text = value.join(", ");
  else if (typeof value === "object") text = JSON.stringify(value, null, 1);
  else text = String(value);
  return text.length > max ? text.slice(0, max - 1) + "…" : text;
}

function changeText(change: Change): string {
  const label = fieldLabel(change.field);
  if (change.field === "prompts") {
    const parts = [
      change.added && `${fmt(change.added, 0)} added`,
      change.removed && `${fmt(change.removed, 0)} removed`,
    ];
    const counted = `${fmt(Number(change.before), 0)} → ${fmt(Number(change.after), 0)}`;
    const what = parts.filter(Boolean).join(", ");
    return `${label}: ${what ? `${what} (${counted})` : "new order"}`;
  }
  if (change.field === "system_prompt") {
    return `${label}: new text (${fmt(Number(change.before), 0)} → ${fmt(Number(change.after), 0)} characters)`;
  }
  if (change.field === "pictures") return `${label}: ${change.before} → ${change.after}`;
  if (change.field === "description") return `${label} changed`;
  return `${label}: ${valueText(change.field, change.before)} → ${valueText(change.field, change.after)}`;
}

function ChangesCell({ revision, oldest }: { revision: Revision; oldest: boolean }) {
  if (!revision.changes.length) {
    return <span className="muted">{oldest ? "Created" : "Saved again (no visible change)"}</span>;
  }
  return (
    <ul className="m-0 pl-4">
      {revision.changes.map((change) => (
        <li key={change.field}>{changeText(change)}</li>
      ))}
    </ul>
  );
}

function RunLinks({ runs, count }: { runs: Revision["runs"]; count: number }) {
  if (!runs.length) return <span className="muted">–</span>;
  return (
    <ul className="m-0 pl-4">
      {runs.map((run) => (
        <li key={run.id}>
          <Link to={`/runs/${run.id}`}>
            #{run.id} {run.name}
          </Link>
        </li>
      ))}
      {count > runs.length && <li className="muted">and {fmt(count - runs.length, 0)} older runs</li>}
    </ul>
  );
}

type RowActions = { onDetails: (r: Revision) => void; onClone?: (r: Revision) => void };

function revisionColumns(newest: number, oldest: number, actions: RowActions): Column<Revision>[] {
  return [
    {
      key: "number",
      label: "Revision",
      value: (r) => r.number,
      render: (r) => (
        <>
          #{r.number} {r.number === newest && <span className="muted">(current)</span>}
        </>
      ),
    },
    { key: "created_at", label: "Saved", value: (r) => r.created_at, render: (r) => fmtDate(r.created_at, "minutes") },
    { key: "created_by", label: "By", value: (r) => r.created_by || "–" },
    {
      key: "changes",
      label: "Changes",
      value: (r) => r.changes.map(changeText).join("; "),
      render: (r) => <ChangesCell revision={r} oldest={r.number === oldest} />,
      wrap: true,
      noSort: true,
    },
    {
      key: "runs",
      label: "Runs that used it",
      value: (r) => r.run_count,
      filterText: (r) => r.runs.map((run) => `#${run.id} ${run.name}`).join(" "),
      render: (r) => <RunLinks runs={r.runs} count={r.run_count} />,
      wrap: true,
    },
    {
      key: "actions",
      label: "",
      value: () => "",
      noSort: true,
      noFilter: true,
      stop: true,
      render: (r) => (
        <div className="row nowrap">
          <Button variant="outline" size="sm" type="button" onClick={() => actions.onDetails(r)}>
            Details
          </Button>
          {actions.onClone && (
            <Button
              variant="outline"
              size="sm"
              type="button"
              onClick={() => actions.onClone!(r)}
              title="Opens a new item as it was in this revision; nothing is saved until you press Save"
            >
              Clone
            </Button>
          )}
        </div>
      ),
    },
  ];
}

// ---------------------------------------------------------------- details of one revision

type Details = {
  number: number;
  previous: number | null;
  settings: Change[];
  prompts?: {
    before: number;
    after: number;
    added: string[];
    removed: string[];
    added_count: number;
    removed_count: number;
  };
  system_prompt?: { before: string; after: string };
};

const SETTING_TEXT_MAX = 100_000;

function SettingsChanged({ settings }: { settings: Change[] }) {
  if (!settings.length) return null;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Setting</th>
            <th>Before</th>
            <th>After</th>
          </tr>
        </thead>
        <tbody>
          {settings.map((change) => (
            <tr key={change.field}>
              <td>{fieldLabel(change.field)}</td>
              <td className="whitespace-pre-wrap break-words">
                {valueText(change.field, change.before, SETTING_TEXT_MAX)}
              </td>
              <td className="whitespace-pre-wrap break-words">
                {valueText(change.field, change.after, SETTING_TEXT_MAX)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function PromptList({ title, texts, count }: { title: string; texts: string[]; count: number }) {
  if (!count) return null;
  const more = count - texts.length;
  return (
    <div className="stack">
      <b>
        {title} ({fmt(count, 0)})
      </b>
      <ol className="m-0 pl-6 stack">
        {texts.map((text, i) => (
          <li key={i} className="whitespace-pre-wrap break-words">
            {text}
          </li>
        ))}
      </ol>
      {more > 0 && <div className="muted">and {fmt(more, 0)} more (clone it to see them all)</div>}
    </div>
  );
}

function SystemPromptChange({ texts }: { texts: { before: string; after: string } }) {
  return (
    <div className="json-pair">
      {(["before", "after"] as const).map((side) => (
        <div key={side} className="stack">
          <b>{side === "before" ? "System prompt before" : "System prompt after"}</b>
          <textarea
            className="prompt-text"
            value={texts[side]}
            rows={8}
            readOnly
            aria-label={`System prompt ${side}`}
          />
        </div>
      ))}
    </div>
  );
}

function DetailsWindow({
  path,
  revision,
  onClone,
  onClose,
}: {
  path: string;
  revision: Revision;
  onClone?: (r: Revision) => void;
  onClose: () => void;
}) {
  const { data, error } = useLoad(() => api<Details>(`${path}/revisions/${revision.number}`), [path, revision.number]);
  const nothing = data && !data.settings.length && !data.prompts && !data.system_prompt;
  return (
    <Modal title={`Revision #${revision.number} of ${revision.name}`} onClose={onClose} wide>
      <div className="stack">
        <ErrorBox error={error} />
        {data ? (
          <>
            <p className="muted m-0">
              {data.previous
                ? `Changes since revision #${data.previous}. Saved ${fmtDate(revision.created_at, "minutes")} by ${revision.created_by || "–"}.`
                : `The first revision: everything it held when it was saved, ${fmtDate(revision.created_at, "minutes")} by ${revision.created_by || "–"}.`}
            </p>
            {nothing && <div className="muted">Saved again without a visible change.</div>}
            <SettingsChanged settings={data.settings} />
            {data.prompts && (
              <>
                <div className="muted">
                  Prompts: {fmt(data.prompts.before, 0)} → {fmt(data.prompts.after, 0)}
                </div>
                <PromptList title="Added" texts={data.prompts.added} count={data.prompts.added_count} />
                <PromptList title="Removed" texts={data.prompts.removed} count={data.prompts.removed_count} />
              </>
            )}
            {data.system_prompt && <SystemPromptChange texts={data.system_prompt} />}
          </>
        ) : (
          !error && <div className="muted">Loading…</div>
        )}
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            Close
          </Button>
          {onClone && (
            <Button type="button" onClick={() => onClone(revision)}>
              Clone
            </Button>
          )}
        </div>
      </div>
    </Modal>
  );
}

// ---------------------------------------------------------------- the list of revisions

function RevisionsWindow({
  path,
  title,
  onClone,
  onClose,
}: {
  path: string;
  title: string;
  onClone?: (draftPath: string) => void;
  onClose: () => void;
}) {
  const { data, error } = useLoad(() => api<Revision[]>(`${path}/revisions`), [path]);
  const [shown, setShown] = useState<Revision | null>(null);
  const cloneOne = onClone ? (r: Revision) => onClone(`${path}/revisions/${r.number}/clone`) : undefined;
  const numbers = (data ?? []).map((r) => r.number);
  const columns = revisionColumns(Math.max(...numbers), Math.min(...numbers), {
    onDetails: setShown,
    onClone: cloneOne,
  });
  return (
    <Modal title={`Revisions of ${title}`} onClose={onClose} wide>
      <div className="stack">
        <p className="muted m-0">
          Newest first. <Info text={REVISIONS_INFO} />
        </p>
        <ErrorBox error={error} />
        {data ? (
          <DataTable
            rows={data}
            columns={columns}
            rowKey={(r) => r.id}
            onRowClick={setShown}
            defaultSort={{ key: "number", desc: true }}
            storageKey="revisions"
            empty="No revisions yet."
          />
        ) : (
          !error && <div className="muted">Loading…</div>
        )}
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            Close
          </Button>
        </div>
      </div>
      {shown && <DetailsWindow path={path} revision={shown} onClone={cloneOne} onClose={() => setShown(null)} />}
    </Modal>
  );
}

/** "Revisions" for the top of a suite, prompt set or system prompt window. path: e.g. "/suites/3".
 *  onClone (testers and up): "Clone" on each revision; gets the address of its draft, which the page opens. */
export function RevisionsButton({
  path,
  title,
  onClone,
}: {
  path: string;
  title: string;
  onClone?: (draftPath: string) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        variant="outline"
        type="button"
        onClick={() => setOpen(true)}
        title="Every saved state: what changed, who saved it, and the runs that used it"
      >
        Revisions
      </Button>
      {open && <RevisionsWindow path={path} title={title} onClone={onClone} onClose={() => setOpen(false)} />}
    </>
  );
}
