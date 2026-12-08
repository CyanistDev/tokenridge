// Audit log (admins): who changed what, when and from where. Written by the app (audit.py), read only.
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { fmt, fmtDate } from "../format";
import { AuditDetails, AuditEvent, AuditLine } from "../types";
import { Column, DataTable, ErrorBox, Info, Modal, useLoad } from "../components";
import { useAiPage } from "../ai";
import { Button } from "@/components/ui/button";

type AuditList = { events: AuditEvent[]; total: number; enabled: boolean };
type Item = Record<string, unknown>;

function itemText(event: AuditEvent): string {
  if (!event.target_kind) return "";
  const number = event.target_id === null ? "" : ` #${event.target_id}`;
  return `${event.target_kind}${number} ${event.target_name}`.trim();
}

/** Runs have their own page: link to it, unless this line deleted the run. */
function ItemCell({ event }: { event: AuditEvent }) {
  const text = itemText(event);
  const linked = event.target_kind === "run" && event.target_id !== null && !event.action.startsWith("Deleted");
  if (!text) return <span className="muted">–</span>;
  return linked ? <Link to={`/runs/${event.target_id}`}>{text}</Link> : <span>{text}</span>;
}

/** The item as formatted JSON; the fields that changed are highlighted. */
function JsonView({ item, changed }: { item: Item; changed: string[] }) {
  const keys = Object.keys(item);
  return (
    <pre className="code json-view">
      {"{\n"}
      {keys.map((key, i) => {
        const value = JSON.stringify(item[key], null, 2).replace(/\n/g, "\n  ");
        const line = `  ${JSON.stringify(key)}: ${value}${i < keys.length - 1 ? "," : ""}\n`;
        return changed.includes(key) ? (
          <mark key={key} className="json-changed">
            {line}
          </mark>
        ) : (
          <span key={key}>{line}</span>
        );
      })}
      {"}"}
    </pre>
  );
}

/** The line's details, loaded when its window opens (the list leaves them out: they can be large). */
function ChangesWindow({ event, onClose }: { event: AuditEvent; onClose: () => void }) {
  const line = useLoad(() => api<AuditLine>(`/audit/${event.id}`), [event.id]);
  return (
    <Modal title={`${event.action}: ${itemText(event) || fmtDate(event.at)}`} onClose={onClose} wide>
      <ErrorBox error={line.error} />
      {line.data ? <Changes details={line.data.details} /> : !line.error && <div className="muted">Loading…</div>}
    </Modal>
  );
}

function Changes({ details }: { details: AuditDetails }) {
  const { before, after, changed = [], ...other } = details;
  return (
    <div className="stack">
      {changed.length > 0 && <div className="muted small">Highlighted: what changed ({changed.join(", ")}).</div>}
      <div className={before && after ? "json-pair" : ""}>
        {before && (
          <div>
            <b>Before</b>
            <JsonView item={before} changed={changed} />
          </div>
        )}
        {after && (
          <div>
            <b>After</b>
            <JsonView item={after} changed={changed} />
          </div>
        )}
      </div>
      {Object.keys(other).length > 0 && <JsonView item={other} changed={[]} />}
    </div>
  );
}

const BUTTON_TEXT = {
  changes: "Show changes",
  item: "Show item",
  deleted: "Show deleted item",
  details: "Show details",
};

export function AuditLogPage() {
  const { data, error } = useLoad(() => api<AuditList>("/audit"), []);
  const [open, setOpen] = useState<AuditEvent | null>(null);
  useAiPage("Audit log");
  const shown = data?.events.length ?? 0;

  const columns: Column<AuditEvent>[] = [
    {
      key: "at",
      label: "Time",
      value: (e) => e.at,
      filterText: (e) => fmtDate(e.at),
      render: (e) => <span className="nowrap">{fmtDate(e.at)}</span>,
    },
    {
      key: "username",
      label: "User",
      value: (e) => e.username || null,
      render: (e) => (e.username ? <b>{e.username}</b> : <span className="muted">–</span>),
    },
    { key: "action", label: "Action", value: (e) => e.action, wrap: true },
    { key: "item", label: "Item", value: itemText, wrap: true, render: (e) => <ItemCell event={e} /> },
    {
      key: "changes",
      label: (
        <>
          Changes
          <Info text={"The item as JSON, before and after.\nWhat changed is highlighted.\nSecrets show as (hidden)."} />
        </>
      ),
      value: () => null,
      noFilter: true,
      noSort: true,
      render: (e) =>
        e.shows ? (
          <Button variant="outline" size="sm" onClick={() => setOpen(e)}>
            {BUTTON_TEXT[e.shows]}
          </Button>
        ) : (
          <span className="muted">–</span>
        ),
    },
    {
      key: "address",
      label: (
        <>
          From
          <Info text="The network address the change came from. Behind a proxy, the proxy's address unless FORWARDED_ALLOW_IPS names it." />
        </>
      ),
      value: (e) => e.address || null,
      render: (e) => <span className="mono small">{e.address || "–"}</span>,
    },
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Audit log</h1>
          <div className="muted">
            Who created, changed or deleted what, and every sign-in. What is recorded and for how long: Settings → Audit
            log.
          </div>
        </div>
        <div className="row">
          <Button asChild variant="outline">
            <Link to="/settings#audit">Audit settings</Link>
          </Button>
        </div>
      </div>
      {data && !data.enabled && (
        <div className="alert info row justify-between">
          <span>The audit log is turned off, so nothing is recorded. Turn it on in Settings → Audit log.</span>
          <Button asChild>
            <Link to="/settings#audit">Open audit settings</Link>
          </Button>
        </div>
      )}
      {data && data.total > shown && (
        <div className="muted small">
          Showing the newest {fmt(shown, 0)} of {fmt(data.total, 0)} lines.
        </div>
      )}
      <ErrorBox error={error} />
      <div className="card flush">
        {data && (
          <DataTable
            rows={data.events}
            columns={columns}
            rowKey={(e) => e.id}
            defaultSort={{ key: "at", desc: true }}
            storageKey="audit"
            empty="Nothing recorded yet."
          />
        )}
      </div>
      {open && <ChangesWindow event={open} onClose={() => setOpen(null)} />}
    </>
  );
}
