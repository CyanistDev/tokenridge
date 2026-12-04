// Admin only. Tabs: trusted CA certificates, agents, SSO (OpenID Connect) and more. Users and groups are on the Access page.
import { FormEvent, useState } from "react";
import { api } from "../api";
import { NAME_MAX } from "../constants";
import { fmtDate } from "../format";
import {
  CharCount,
  Column,
  DataTable,
  ErrorBox,
  Field,
  Modal,
  Tabs,
  useDialog,
  useHashTab,
  useAction,
  useLoad,
} from "../components";
import { SsoTab } from "./SsoSettings";
import { useAiPage } from "../ai";
import { AuditTab, DefaultsTab, PlannedTab, StorageTab, TasksTab } from "./SettingsTabs";
import { AgentsTab } from "./AgentsSettings";
import { KubeconfigsTab } from "./KubeconfigSettings";
import { Button } from "@/components/ui/button";

// Tabs of the Settings page, in the order a new install is set up; each is kept in
// the address (#sso, #defaults, ...) so links and reloads open it. The first one opens without a hash.
const TABS = [
  { id: "agents", label: "Agents" },
  { id: "certs", label: "Trusted certificates" },
  { id: "sso", label: "SSO (OpenID Connect)" },
  { id: "kubeconfigs", label: "Kubeconfigs" },
  { id: "defaults", label: "Suite defaults" },
  { id: "tasks", label: "Tasks" },
  { id: "planned", label: "Planned tests" },
  { id: "storage", label: "Storage" },
  { id: "audit", label: "Audit log" },
] as const;
type TabId = (typeof TABS)[number]["id"];

type CaCert = {
  id: number;
  name: string;
  subject: string;
  expires: string;
  fingerprint: string;
  count: number;
  created_at: string;
};

function CaForm({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState("");
  const [pem, setPem] = useState("");
  const action = useAction();

  async function submit(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(() => api("/settings/ca-certs", "POST", { name, pem }));
    if (ok) onSaved();
  }

  return (
    <Modal title="Add trusted CA certificate" onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <ErrorBox error={action.error} />
        <Field label="Name" hint={<CharCount value={name} max={NAME_MAX} />}>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Company root CA"
            maxLength={NAME_MAX}
            required
            autoFocus
          />
        </Field>
        <Field
          label="Certificate (PEM)"
          hint="Paste the text of the .pem / .crt file, or choose the file below. A chain with several certificates is fine."
        >
          <textarea
            className="mono"
            rows={9}
            value={pem}
            onChange={(e) => setPem(e.target.value)}
            placeholder="-----BEGIN CERTIFICATE-----"
            required
          />
        </Field>
        <input
          type="file"
          accept=".pem,.crt,.cer,.txt"
          aria-label="Certificate file"
          onChange={(e) => e.target.files?.[0]?.text().then(setPem)}
        />
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button>Add certificate</Button>
        </div>
      </form>
    </Modal>
  );
}

export function SettingsPage() {
  useAiPage("Settings");
  const certs = useLoad(() => api<CaCert[]>("/settings/ca-certs"), []);
  const [adding, setAdding] = useState(false);
  // The tab is kept in the address (#sso) so links and reloads open the right one.
  const [tab, chooseTab] = useHashTab<TabId>(
    TABS.map((t) => t.id),
    TABS[0].id,
  );
  const dialog = useDialog();

  async function removeCert(cert: CaCert) {
    const yes = await dialog.confirm({
      title: "Remove this certificate?",
      message: `"${cert.name}" will no longer be trusted. Endpoints that rely on it will fail their TLS check.`,
      confirmLabel: "Remove",
      danger: true,
    });
    if (!yes) return;
    await api(`/settings/ca-certs/${cert.id}`, "DELETE").catch((e) => certs.setError(e.message));
    certs.reload();
  }

  const certColumns: Column<CaCert>[] = [
    {
      key: "name",
      label: "Name",
      value: (c) => c.name,
      wrap: true,
      render: (c) => (
        <>
          <b>{c.name}</b>
          {c.count > 1 && <span className="muted"> · {c.count} certificates</span>}
        </>
      ),
    },
    {
      key: "subject",
      label: "Subject",
      value: (c) => c.subject,
      wrap: true,
      render: (c) => <span className="mono">{c.subject}</span>,
    },
    {
      key: "expires",
      label: "Expires",
      value: (c) => c.expires,
      render: (c) =>
        new Date(c.expires) < new Date() ? (
          <span className="badge failed">expired {fmtDate(c.expires, "date")}</span>
        ) : (
          fmtDate(c.expires, "date")
        ),
    },
    {
      key: "fingerprint",
      label: "SHA-256 fingerprint",
      value: (c) => c.fingerprint,
      render: (c) => <span className="mono">{c.fingerprint}…</span>,
    },
    {
      key: "created_at",
      label: "Added",
      value: (c) => c.created_at,
      filterText: (c) => fmtDate(c.created_at),
      render: (c) => fmtDate(c.created_at),
    },
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      render: (c) => (
        <div className="text-right">
          <Button variant="danger" onClick={() => removeCert(c)}>
            Remove
          </Button>
        </div>
      ),
    },
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Settings</h1>
          <div className="muted">
            Only admins can see this page. Users and groups are on the <b>Access</b> page.
          </div>
        </div>
      </div>
      <Tabs tabs={[...TABS]} active={tab} onChange={chooseTab} />
      {dialog.node}
      {tab === "agents" ? (
        <AgentsTab />
      ) : tab === "kubeconfigs" ? (
        <KubeconfigsTab />
      ) : tab === "sso" ? (
        <SsoTab />
      ) : tab === "defaults" ? (
        <DefaultsTab />
      ) : tab === "storage" ? (
        <StorageTab />
      ) : tab === "audit" ? (
        <AuditTab />
      ) : tab === "planned" ? (
        <PlannedTab />
      ) : tab === "tasks" ? (
        <TasksTab />
      ) : (
        <div className="stack">
          <section>
            <div className="row justify-between mb-10">
              <div>
                <h2 className="m-0">Trusted CA certificates</h2>
                <div className="muted small">
                  Trusted for every HTTPS endpoint and for curl and helm tasks, in addition to the public CAs. Use this
                  for a company CA or a self-signed server.
                </div>
              </div>
              <Button onClick={() => setAdding(true)}>Add certificate</Button>
            </div>
            <ErrorBox error={certs.error} />
            <div className="card flush">
              {certs.data && (
                <DataTable
                  rows={certs.data}
                  columns={certColumns}
                  rowKey={(c) => c.id}
                  defaultSort={{ key: "created_at", desc: true }}
                  storageKey="ca-certs"
                  empty="No extra certificates. Only public CAs are trusted."
                />
              )}
            </div>
          </section>
        </div>
      )}
      {adding && (
        <CaForm
          onClose={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            certs.reload();
          }}
        />
      )}
    </>
  );
}
