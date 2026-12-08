// Settings -> Kubeconfigs (admin): the kubeconfigs that kubectl and helm tasks use. The content is
// stored encrypted and never shown again; the list shows each one's contexts and cluster addresses.
import { FormEvent, useState } from "react";
import { api } from "../api";
import { fmtDate } from "../format";
import { AGENT_TEXT, KUBECONFIG_TEXT } from "../texts";
import { Kubeconfig, KubeconfigTest } from "../types";
import {
  AgentSelect,
  CharCount,
  CheckLine,
  Column,
  DataTable,
  ErrorBox,
  Field,
  Info,
  Modal,
  useAction,
  useDialog,
  useLoad,
} from "../components";
import { Button } from "@/components/ui/button";

const KUBECONFIG_NAME_MAX = 50;

function KubeconfigForm({
  item,
  onClose,
  onSaved,
}: {
  item: Kubeconfig | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [name, setName] = useState(item?.name ?? "");
  const [content, setContent] = useState("");
  const action = useAction();

  async function submit(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(() =>
      item
        ? api(`/kubeconfigs/${item.id}`, "PUT", content ? { name, content } : { name })
        : api("/kubeconfigs", "POST", { name, content }),
    );
    if (ok) onSaved();
  }

  return (
    <Modal title={item ? `Edit "${item.name}"` : "Add kubeconfig"} onClose={onClose} wide>
      <form onSubmit={submit} className="stack">
        <ErrorBox error={action.error} />
        <Field label="Name" hint={<CharCount value={name} max={KUBECONFIG_NAME_MAX} />}>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={KUBECONFIG_NAME_MAX}
            placeholder="GPU cluster"
            required
            autoFocus
          />
        </Field>
        <Field
          label="Kubeconfig (YAML)"
          info={KUBECONFIG_TEXT.content}
          hint={item ? "Leave empty to keep the stored one. It is never shown again." : "It is never shown again."}
        >
          <textarea
            className="mono"
            rows={14}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder={"apiVersion: v1\nkind: Config\nclusters:\n- name: lab\n  cluster:\n    server: https://…"}
            required={!item}
          />
        </Field>
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button>{item ? "Save" : "Add kubeconfig"}</Button>
        </div>
      </form>
    </Modal>
  );
}

/** Ask the agent to test a kubeconfig; a failed request is shown as a failed test. */
function runKubeconfigTest(id: number, agentId: number): Promise<KubeconfigTest> {
  return api<KubeconfigTest>(`/kubeconfigs/${id}/test?agent_id=${agentId}`, "POST").catch((e): KubeconfigTest => ({
    ok: false,
    server_version: "",
    error: (e as Error).message,
    permissions: "",
    permissions_error: "not tested",
  }));
}

/** The rows of `kubectl auth can-i --list` (without its header line). */
const permissionRows = (table: string) =>
  table
    .split("\n")
    .slice(1)
    .filter((line) => line.trim()).length;

/** The two lines of a test: the cluster's answer, then the permissions (with a button to read them). */
function TestLines({
  result,
  showPermissions,
}: {
  result: KubeconfigTest | "busy" | undefined;
  showPermissions: () => void;
}) {
  if (!result || result === "busy") {
    return ["Cluster", "Permissions"].map((label) => (
      <div key={label} className="check-line">
        <span className="check-mark muted">–</span>
        <b>{label}</b> <span className="muted">{result === "busy" ? "testing…" : "not tested"}</span>
      </div>
    ));
  }
  const cluster = result.ok ? `answered, Kubernetes ${result.server_version || "(version not given)"}` : result.error;
  const rows = permissionRows(result.permissions);
  return (
    <>
      <CheckLine ok={result.ok} label="Cluster" detail={cluster} />
      <div className="row gap-6">
        <CheckLine
          ok={!!result.permissions}
          label="Permissions"
          detail={result.permissions ? `${rows} rule${rows === 1 ? "" : "s"}` : result.permissions_error}
        />
        {result.permissions && (
          <Button variant="outline" size="sm" onClick={showPermissions}>
            Show
          </Button>
        )}
      </div>
    </>
  );
}

export function KubeconfigsTab() {
  const items = useLoad(() => api<Kubeconfig[]>("/kubeconfigs"), []);
  const [editing, setEditing] = useState<Kubeconfig | "new" | null>(null);
  const dialog = useDialog();
  const [checkAgent, setCheckAgent] = useState<number | null>(null); // the test runs on an agent
  const [tests, setTests] = useState<Record<number, KubeconfigTest | "busy">>({});
  const [permissionsOf, setPermissionsOf] = useState<{ name: string; table: string } | null>(null);

  async function test(item: Kubeconfig) {
    if (checkAgent === null) return;
    setTests((t) => ({ ...t, [item.id]: "busy" }));
    const result = await runKubeconfigTest(item.id, checkAgent);
    setTests((t) => ({ ...t, [item.id]: result }));
  }

  async function remove(item: Kubeconfig) {
    const yes = await dialog.confirm({
      title: `Remove "${item.name}"?`,
      message: "kubectl and helm tasks that use it fail with a note until they get another kubeconfig.",
      confirmLabel: "Remove",
      danger: true,
    });
    if (!yes) return;
    try {
      await api(`/kubeconfigs/${item.id}`, "DELETE");
    } catch (e) {
      items.setError((e as Error).message);
    }
    items.reload();
  }

  const columns: Column<Kubeconfig>[] = [
    { key: "name", label: "Name", value: (k) => k.name, wrap: true, render: (k) => <b>{k.name}</b> },
    {
      key: "clusters",
      label: "Clusters",
      value: (k) => k.clusters.map((c) => `${c.name} ${c.server}`).join(" "),
      wrap: true,
      render: (k) => (
        <div className="stack-tight">
          {k.clusters.map((c) => (
            <div key={c.name}>
              {c.name} <span className="mono muted small">{c.server}</span>
            </div>
          ))}
        </div>
      ),
    },
    { key: "contexts", label: "Contexts", value: (k) => k.contexts.join(", "), wrap: true },
    { key: "created_at", label: "Added", value: (k) => k.created_at, render: (k) => fmtDate(k.created_at) },
    {
      key: "test",
      label: (
        <>
          Test <Info text={KUBECONFIG_TEXT.test} />
        </>
      ),
      value: () => null,
      noFilter: true,
      noSort: true,
      className: "kube-test-col",
      render: (k) => (
        <div className="stack-tight small">
          <TestLines
            result={tests[k.id]}
            showPermissions={() => {
              const result = tests[k.id];
              if (result && result !== "busy") setPermissionsOf({ name: k.name, table: result.permissions });
            }}
          />
        </div>
      ),
    },
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      render: (k) => (
        <div className="row gap-6 justify-end">
          <Button
            variant="outline"
            onClick={() => test(k)}
            disabled={checkAgent === null || tests[k.id] === "busy"}
            title={checkAgent === null ? "Pick an agent in Check from first: the test runs on an agent" : undefined}
          >
            Test
          </Button>
          <Button variant="outline" onClick={() => setEditing(k)}>
            Edit
          </Button>
          <Button variant="danger" onClick={() => remove(k)}>
            Remove
          </Button>
        </div>
      ),
    },
  ];

  return (
    <section>
      {dialog.node}
      <div className="row justify-between mb-10">
        <div>
          <h2 className="m-0">
            Kubeconfigs <Info text={KUBECONFIG_TEXT.what} />
          </h2>
          <div className="muted small">
            For kubectl and helm tasks in New run. Stored encrypted; the agent gets one only while a task uses it.
          </div>
        </div>
        <div className="row">
          {(items.data?.length ?? 0) > 0 && (
            <div className="row gap-6" title="The agent that runs the tests">
              <span className="small">
                Check from <Info text={AGENT_TEXT.checkFrom} />
              </span>
              <AgentSelect value={checkAgent} onChange={setCheckAgent} ariaLabel="Check from agent" compact />
            </div>
          )}
          <Button onClick={() => setEditing("new")}>Add kubeconfig</Button>
        </div>
      </div>
      <ErrorBox error={items.error} />
      <div className="card flush">
        {items.data && (
          <DataTable
            rows={items.data}
            columns={columns}
            rowKey={(k) => k.id}
            defaultSort={{ key: "name", desc: false }}
            storageKey="kubeconfigs"
            empty="No kubeconfigs yet."
          />
        )}
      </div>
      {permissionsOf && (
        <Modal title={`What "${permissionsOf.name}" may do`} onClose={() => setPermissionsOf(null)} wide>
          <div className="stack">
            <div className="muted small">
              From <code>kubectl auth can-i --list</code> in the kubeconfig&apos;s namespace: each row is a kind of item
              and the actions (verbs) allowed on it; * means all.
            </div>
            <pre className="code">{permissionsOf.table}</pre>
          </div>
        </Modal>
      )}
      {editing && (
        <KubeconfigForm
          item={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            items.reload();
          }}
        />
      )}
    </section>
  );
}
