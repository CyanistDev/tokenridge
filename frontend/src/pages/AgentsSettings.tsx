// Settings -> Agents (admin): the agents that run the tests, their status, adding and removing them.
import { FormEvent, useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { fmtDate } from "../format";
import { AGENT_STATUS_LABEL, AGENT_TEXT } from "../texts";
import { Agent } from "../types";
import {
  AgentVersionWarning,
  CharCount,
  Column,
  CommandText,
  CopyButton,
  DataTable,
  ErrorBox,
  Field,
  HoverTip,
  Info,
  Modal,
  useDialog,
  useAction,
  useLoad,
} from "../components";
import { Button } from "@/components/ui/button";

const AGENT_NAME_MAX = 50;
const STATUS_CLASS: Record<Agent["status"], string> = {
  online: "completed",
  busy: "running",
  offline: "warn",
  off: "cancelled",
  needs_token: "warn",
};

/** The command that starts an agent on another machine. */
function dockerCommand(token: string): string {
  return [
    "docker run -d --name tokenridge-agent --restart unless-stopped \\",
    `  -e TOKENRIDGE_URL=${window.location.origin} \\`,
    `  -e TOKENRIDGE_AGENT_TOKEN=${token} \\`,
    "  cyanistdev/tokenridge-agent",
  ].join("\n");
}

type ShownToken = { name: string; token: string };

function TokenShown({ name, token, onClose }: ShownToken & { onClose: () => void }) {
  return (
    <Modal title={`Sign-up token for "${name}"`} onClose={onClose}>
      <div className="stack">
        <div className="alert info">
          Copy it now: it is shown only once. <Info text={AGENT_TEXT.signup} />
        </div>
        <div className="row gap-6">
          <code className="mono wrap">{token}</code>
          <CopyButton text={token} />
        </div>
        <div>
          <div className="muted small mb-6">Start the agent on the machine next to your model server:</div>
          <CommandText text={dockerCommand(token)} />
          <div className="muted small mt-6">
            The agent only connects out to this app, so that machine needs no open port. Use the address under which
            that machine reaches this app.
          </div>
        </div>
        <div className="modal-foot">
          <Button onClick={onClose}>Done</Button>
        </div>
      </div>
    </Modal>
  );
}

function AgentForm({
  agent,
  onClose,
  onSaved,
}: {
  agent: Agent | null;
  onClose: () => void;
  onSaved: (name: string, token: string | null) => void;
}) {
  const [name, setName] = useState(agent?.name ?? "");
  const action = useAction();

  async function submit(event: FormEvent) {
    event.preventDefault();
    await action.run(async () => {
      if (agent) {
        await api(`/agents/${agent.id}`, "PUT", { name });
        onSaved(name, null);
      } else {
        const made = await api<{ signup_token: string }>("/agents", "POST", { name });
        onSaved(name, made.signup_token);
      }
    });
  }

  return (
    <Modal title={agent ? "Rename agent" : "Add agent"} onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <ErrorBox error={action.error} />
        <Field label="Name" hint={<CharCount value={name} max={AGENT_NAME_MAX} />}>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="GPU server 1"
            maxLength={AGENT_NAME_MAX}
            required
            autoFocus
          />
        </Field>
        {!agent && (
          <div className="muted small">
            Next you get a sign-up token and the command that starts the agent on another machine.
          </div>
        )}
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button>{agent ? "Save" : "Add agent"}</Button>
        </div>
      </form>
    </Modal>
  );
}

function versionsText(agent: Agent): string {
  const v = agent.versions;
  if (!v.guidellm && !v.aiperf) return "—";
  return `GuideLLM ${v.guidellm ?? "?"} · AIPerf ${v.aiperf ?? "?"}`;
}

/** The page itself came over plain HTTP: agents elsewhere would talk to the app unencrypted too. */
const plainHttp = window.location.protocol === "http:";

export function AgentsTab() {
  const agents = useLoad(() => api<Agent[]>("/agents"), [], 5000);
  const signUp = useLoad(() => api<{ secure_agents: boolean }>("/agents/sign-up"), []);
  const secure = signUp.data?.secure_agents ?? false;
  const [editing, setEditing] = useState<Agent | "new" | null>(null);
  const [token, setToken] = useState<ShownToken | null>(null);
  const dialog = useDialog();

  async function act(action: () => Promise<unknown>) {
    try {
      await action();
    } catch (e) {
      agents.setError((e as Error).message);
    }
    agents.reload();
  }

  async function remove(agent: Agent) {
    const yes = await dialog.confirm({
      title: `Remove "${agent.name}"?`,
      message:
        "Its key stops working at once. A test it is running is cancelled, and its waiting tests fail. Results of finished tests stay.",
      confirmLabel: "Remove",
      danger: true,
    });
    if (yes) act(() => api(`/agents/${agent.id}`, "DELETE"));
  }

  async function newToken(agent: Agent) {
    const yes = await dialog.confirm({
      title: `New sign-up token for "${agent.name}"?`,
      message: "The old token and the agent's current key stop working. Start the agent again with the new token.",
      confirmLabel: "Make new token",
    });
    if (!yes) return;
    await act(async () => {
      const made = await api<{ signup_token: string }>(`/agents/${agent.id}/signup-token`, "POST");
      setToken({ name: agent.name, token: made.signup_token });
    });
  }

  const columns: Column<Agent>[] = [
    {
      key: "name",
      label: "Name",
      value: (a) => a.name,
      wrap: true,
      render: (a) => (
        <>
          <b>{a.name}</b>
          {a.shared_key && <div className="muted small">Uses the shared .env token</div>}
        </>
      ),
    },
    {
      key: "status",
      label: (
        <>
          Status <Info text={AGENT_TEXT.status} />
        </>
      ),
      value: (a) => AGENT_STATUS_LABEL[a.status],
      render: (a) => (
        <>
          <span className={`badge ${STATUS_CLASS[a.status]}`}>{AGENT_STATUS_LABEL[a.status]}</span>
          {a.current_run_id && (
            <div className="small">
              <Link to={`/runs/${a.current_run_id}`}>Run #{a.current_run_id}</Link>
            </div>
          )}
        </>
      ),
    },
    {
      key: "last_contact_at",
      label: "Last contact",
      value: (a) => a.last_contact_at ?? "",
      filterText: (a) => (a.last_contact_at ? fmtDate(a.last_contact_at) : "never"),
      render: (a) => (a.last_contact_at ? fmtDate(a.last_contact_at) : <span className="muted">never</span>),
    },
    {
      key: "last_address",
      label: "Connects from",
      value: (a) => a.last_address,
      render: (a) => <span className="mono">{a.last_address || "—"}</span>,
    },
    {
      key: "agent_version",
      label: (
        <>
          Agent version <Info text={AGENT_TEXT.agentVersion} />
        </>
      ),
      value: (a) => a.versions.agent ?? "",
      wrap: true,
      render: (a) =>
        a.agent_version_differs ? (
          <div className="stack-tight">
            <span className="warn-text">{a.versions.agent}</span>
            <AgentVersionWarning appVersion={a.app_version} agentVersion={a.versions.agent ?? null} />
          </div>
        ) : (
          a.versions.agent || "—"
        ),
    },
    {
      key: "versions",
      label: (
        <>
          Engine versions <Info text={AGENT_TEXT.versions} />
        </>
      ),
      value: (a) => versionsText(a),
      wrap: true,
      render: (a) => (
        <>
          {versionsText(a)}
          {a.versions_differ && <span className="badge warn">differs from this app's versions</span>}
        </>
      ),
    },
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      render: (a) => (
        <div className="row gap-6 justify-end">
          <Button variant="outline" onClick={() => setEditing(a)}>
            Rename
          </Button>
          <Button variant="outline" onClick={() => act(() => api(`/agents/${a.id}`, "PUT", { enabled: !a.enabled }))}>
            {a.enabled ? "Turn off" : "Turn on"}
          </Button>
          {secure ? (
            <Button variant="outline" onClick={() => newToken(a)}>
              New sign-up token
            </Button>
          ) : (
            <HoverTip text={AGENT_TEXT.tokenOnlySecure} className="inline-flex">
              <Button variant="outline" disabled className="line-through">
                New sign-up token
              </Button>
            </HoverTip>
          )}
          <Button variant="danger" onClick={() => remove(a)}>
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
            Agents <Info text={AGENT_TEXT.agent} />
          </h2>
          <div className="muted small">
            The programs that run the tests, on any machine that can reach your model servers (beside a server gives the
            cleanest numbers). Tests pick their agent in New run.
          </div>
        </div>
        {secure ? (
          <Button onClick={() => setEditing("new")}>Add agent</Button>
        ) : (
          <HoverTip text={AGENT_TEXT.tokenOnlySecure} className="inline-flex">
            <Button disabled className="line-through">
              Add agent
            </Button>
          </HoverTip>
        )}
      </div>
      <ErrorBox error={agents.error || signUp.error} />
      {secure && (
        <div className="alert info mb-10">
          SECURE_AGENTS is on: agents can join only with a sign-up token made here (Add agent or New sign-up token), not
          with AGENT_SIGNUP_TOKEN from the app's .env file.
        </div>
      )}
      {plainHttp && (agents.data ?? []).length > 0 && (
        <div className="alert info mb-10">
          This app is open over plain HTTP. Agents on other machines receive endpoint API keys and send results over
          that connection, unencrypted: put HTTPS in front of the app (see <b>PUBLIC_URL</b> and <b>COOKIE_SECURE</b> in
          the guide).
        </div>
      )}
      <div className="card flush">
        {agents.data && (
          <DataTable
            rows={agents.data}
            columns={columns}
            rowKey={(a) => a.id}
            defaultSort={{ key: "name", desc: false }}
            storageKey="agents"
            empty={
              secure
                ? "No agents yet. Press Add agent to make a token for one."
                : "No agents yet. Start the agent next to the app with docker compose up -d."
            }
          />
        )}
      </div>
      {editing && (
        <AgentForm
          agent={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={(name, signup) => {
            setEditing(null);
            if (signup) setToken({ name, token: signup });
            agents.reload();
          }}
        />
      )}
      {token && <TokenShown {...token} onClose={() => setToken(null)} />}
    </section>
  );
}
