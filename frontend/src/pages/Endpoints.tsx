import { FormEvent, useRef, useState } from "react";
import { announceEndpointsChanged, api, can } from "../api";
import { NAME_MAX, TEXT_MAX } from "../constants";
import { Endpoint, User } from "../types";
import { useAiPage } from "../ai";
import { AGENT_TEXT } from "../texts";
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
  useDialog,
  useAction,
  useLoad,
} from "../components";
import { Button } from "@/components/ui/button";

const PICK_AGENT = "Pick an agent in Check from first: the checks run on an agent";

type TestResult = {
  ok: boolean;
  models: string[];
  error: string;
  chat_ok: boolean;
  chat_ms: number | null;
  chat_model: string;
  chat_reply: string;
  chat_error: string;
  metrics_ok: boolean;
  metrics_count: number;
  metrics_error: string;
};

/** One line of the test result: ✓ or ✗, what was checked, and the detail (long errors are cut; hover for all). */
function Check({ ok, label, detail }: { ok: boolean; label: string; detail: string }) {
  return (
    <div className="check-line" title={detail}>
      <span className={"check-mark " + (ok ? "good" : "bad")} aria-label={ok ? "passed" : "failed"}>
        {ok ? "✓" : "✗"}
      </span>
      <b>{label}</b> <span className="muted">{detail}</span>
    </div>
  );
}

/** Run the three checks; a failed request is shown as a failed test. */
function runTest(path: string, agentId: number | null, body?: unknown): Promise<TestResult> {
  return api<TestResult>(path + (agentId === null ? "" : `?agent_id=${agentId}`), "POST", body).catch(
    (e): TestResult => ({
      ok: false,
      models: [],
      error: e.message,
      chat_ok: false,
      chat_ms: null,
      chat_model: "",
      chat_reply: "",
      chat_error: "not tested",
      metrics_ok: false,
      metrics_count: 0,
      metrics_error: "not tested",
    }),
  );
}

/** The three lines of a test. Always three (dashes before a test), so nothing moves when the result comes. */
function TestLines({ result, metricsUrl }: { result: TestResult | "busy" | undefined; metricsUrl?: string }) {
  if (!result || result === "busy") {
    return ["Models", "Chat", "Metrics"].map((label) => (
      <div key={label} className="check-line">
        <span className="check-mark muted">–</span>
        <b>{label}</b> <span className="muted">{result === "busy" ? "testing…" : "not tested"}</span>
      </div>
    ));
  }
  const chat = result.chat_ok
    ? `answered in ${result.chat_ms} ms (${result.chat_model}): "${result.chat_reply}"`
    : result.chat_error;
  const metricsError = metricsUrl ? `${result.metrics_error} · ${metricsUrl}` : result.metrics_error;
  return (
    <>
      <Check
        ok={result.ok}
        label="Models"
        detail={result.ok ? result.models.join(", ") || "none listed" : result.error}
      />
      <Check ok={result.chat_ok} label="Chat" detail={chat} />
      <Check
        ok={result.metrics_ok}
        label="Metrics"
        detail={result.metrics_ok ? `${result.metrics_count} server metrics` : metricsError}
      />
    </>
  );
}

const EMPTY = {
  name: "",
  base_url: "",
  api_key: "",
  model: "",
  metrics_url: "",
  tls_verify: true,
  notes: "",
  ai_default: false,
  ai_only: false,
};

/** Scheme, host and port of an address, as the API compares them ("" when it is not an address yet). */
function serverOf(url: string): string {
  try {
    const parts = new URL(url.trim());
    const port = parts.port || (parts.protocol === "https:" ? "443" : parts.protocol === "http:" ? "80" : "");
    return `${parts.protocol}//${parts.hostname.toLowerCase()}:${port}`;
  } catch {
    return "";
  }
}

/** An address as the app compares endpoints: scheme, host, port and path, without a trailing "/v1" or "/"
 * (as `dispatch.server_key`; "" when it is not an address yet). */
function addressOf(url: string): string {
  try {
    const parts = new URL(url.trim());
    const path = parts.pathname.replace(/\/+$/, "").replace(/\/v1$/, "").replace(/\/+$/, "");
    return `${parts.protocol}//${parts.host.toLowerCase()}${path}`;
  } catch {
    return "";
  }
}

/** Other endpoints on the address typed in the form (owner, 2026-12-04/05; runs wait per endpoint):
 * - "model": one of them also has the same model name: saving is refused (the API refuses it too).
 * - "address": only the address is the same: a warning, and Save becomes "Save anyway".
 * Only for an address or model that is new or changed, so older endpoints can still be edited. */
type Clash = { kind: "model" | "address"; others: Endpoint[] } | null;

function clashOf(form: { base_url: string; model: string }, endpoint: Endpoint | null, all: Endpoint[]): Clash {
  const address = addressOf(form.base_url);
  if (!address) return null;
  const sameAddress = all.filter((other) => other.id !== endpoint?.id && addressOf(other.base_url) === address);
  const sameModel = sameAddress.filter((other) => other.model.trim() === form.model.trim());
  const unchanged = endpoint && addressOf(endpoint.base_url) === address;
  if (sameModel.length && !(unchanged && endpoint.model.trim() === form.model.trim())) {
    return { kind: "model", others: sameModel };
  }
  return sameAddress.length && !unchanged ? { kind: "address", others: sameAddress } : null;
}

const namesOf = (others: Endpoint[]) =>
  others
    .slice(0, 3)
    .map((other) => other.name)
    .join(", ") + (others.length > 3 ? ` and ${others.length - 3} more` : "");

function ClashBox({ clash }: { clash: NonNullable<Clash> }) {
  if (clash.kind === "model") {
    return (
      <div className="full alert" role="alert">
        <b>Same address and model name as {namesOf(clash.others)}.</b> This model already has an endpoint, so it cannot
        be saved: two endpoints for one model could test it at the same time and change each other's results. Use that
        endpoint, or change the address or model name.
      </div>
    );
  }
  return (
    <div className="full alert warn" role="alert">
      <b>Same address as {namesOf(clash.others)}.</b> Runs of different endpoints can run at the same time. If these
      endpoints are on one server, their tests can overlap and change each other's results. That is fine for an AI
      gateway that sends each model to its own server.
    </div>
  );
}

/** Save; "Save anyway" (yellow) past an address warning; greyed out, with the reason on hover, for a model
 * that already has an endpoint. */
function SaveButton({ clash }: { clash: Clash }) {
  if (clash?.kind === "model") {
    return (
      <HoverTip text="This address and model name already have an endpoint." className="inline-flex">
        <Button disabled>Save</Button>
      </HoverTip>
    );
  }
  return clash ? <Button variant="warning">Save anyway</Button> : <Button>Save</Button>;
}

function EndpointForm({
  endpoint,
  endpoints,
  agentId,
  setAgentId,
  onClose,
  onSaved,
}: {
  endpoint: Endpoint | null;
  /** All saved endpoints, to warn about a second endpoint with the same address. */
  endpoints: Endpoint[];
  /** The agent the Test button checks from (shared with "Check from" on the page). */
  agentId: number | null;
  setAgentId: (id: number | null) => void;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [form, setForm] = useState(endpoint ? { ...endpoint, api_key: "" } : EMPTY);
  const action = useAction();
  const [result, setResult] = useState<TestResult | "busy">();
  const testNumber = useRef(0); // a test of older values must not show its result
  const clearResult = () => {
    testNumber.current += 1;
    setResult(undefined);
  };
  const set = (key: string, value: unknown) => {
    setForm({ ...form, [key]: value });
    clearResult();
  };
  // When editing, an empty key field means "keep the stored key".
  const apiKey = endpoint && !form.api_key ? null : form.api_key;
  // A stored key only goes to the server it was saved for (the API refuses it for another one).
  const keyNeeded = !!endpoint?.has_api_key && !form.api_key && serverOf(form.base_url) !== serverOf(endpoint.base_url);
  const clash = clashOf(form, endpoint, endpoints);

  async function test() {
    const number = ++testNumber.current;
    const { base_url, metrics_url, model, tls_verify } = form;
    setResult("busy");
    const body = { base_url, metrics_url, model, tls_verify, api_key: apiKey, endpoint_id: endpoint?.id ?? null };
    const answer = await runTest("/endpoints/test", agentId, body);
    if (number === testNumber.current) setResult(answer);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const body = { ...form, api_key: apiKey };
    const ok = await action.run(() =>
      api(endpoint ? `/endpoints/${endpoint.id}` : "/endpoints", endpoint ? "PUT" : "POST", body),
    );
    if (ok) onSaved();
  }

  return (
    <Modal title={endpoint ? "Edit endpoint" : "Add endpoint"} onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <ErrorBox error={action.error} />
        <div className="form-grid">
          <Field label="Name" hint={<CharCount value={form.name} max={NAME_MAX} />}>
            <input
              value={form.name}
              onChange={(e) => set("name", e.target.value)}
              maxLength={NAME_MAX}
              required
              autoFocus
            />
          </Field>
          <Field
            label="Model name"
            info={
              "The model name the server expects in requests. Press Test below to see which names the server offers.\nTo test another model on the same server, add it as its own endpoint."
            }
          >
            <input value={form.model} onChange={(e) => set("model", e.target.value)} placeholder="qwen3-0.6b" />
          </Field>
          <Field
            label="Base URL"
            hint="Usually ends in /v1"
            full
            info="The address of the server's OpenAI-compatible API. From inside Docker, a server on this PC is reached as host.docker.internal instead of localhost."
          >
            <input
              value={form.base_url}
              onChange={(e) => set("base_url", e.target.value)}
              placeholder="http://vllm-endpoint.com:8000/v1"
              required
            />
          </Field>
          {clash && <ClashBox clash={clash} />}
          <Field
            label="API key"
            info="Sent as a Bearer token with every request. It is stored in the app's database and never shown again."
            hint={
              keyNeeded
                ? "The address now points to another server: type the key again."
                : endpoint?.has_api_key
                  ? "A key is stored. Leave empty to keep it."
                  : "Optional. Sent as a Bearer token."
            }
            full
          >
            <input
              type="password"
              value={form.api_key}
              onChange={(e) => set("api_key", e.target.value)}
              autoComplete="off"
              required={keyNeeded}
            />
          </Field>
          <Field
            label="Metrics URL"
            hint="Optional. Leave empty for vLLM."
            full
            info={
              "Where the server publishes its own statistics (Prometheus format).\nEmpty: the base address without /v1, plus /metrics (where vLLM has it).\nNo such page: the server still works; only the server-metrics part of a run stays empty."
            }
          >
            <input
              value={form.metrics_url}
              onChange={(e) => set("metrics_url", e.target.value)}
              placeholder="http://vllm-endpoint.com:8000/metrics"
            />
          </Field>
          <div className="full stack gap-8">
            <label className="check">
              <input
                type="checkbox"
                checked={!form.tls_verify}
                onChange={(e) => set("tls_verify", !e.target.checked)}
              />
              Skip TLS certificate verification
            </label>
            {!form.tls_verify ? (
              <div className="alert warn" role="alert">
                <b>Warning: insecure.</b> The app will not check who it is talking to, so the API key and prompts could
                be read or changed by someone between the app and this endpoint. Use it only on a network you trust. The
                safer fix is to add the endpoint's CA certificate under Settings → Trusted CA certificates.
              </div>
            ) : (
              <span className="muted small">
                For a private or self-signed certificate, an admin can add its CA under Settings → Trusted CA
                certificates.
              </span>
            )}
          </div>
          <div className="full stack gap-8">
            <b>AI assistant</b>
            <label className="check">
              <input type="checkbox" checked={form.ai_default} onChange={(e) => set("ai_default", e.target.checked)} />
              Default for the AI assistant
              <Info text="The assistant panel picks this endpoint by itself. Only one endpoint can be the default: ticking it here unticks the others. Without a default, everyone chooses an endpoint in the panel." />
            </label>
            <label className="check">
              <input type="checkbox" checked={form.ai_only} onChange={(e) => set("ai_only", e.target.checked)} />
              AI assistant only
              <Info text="Used only by the assistant: it is not offered in the New run window and runs cannot use it." />
            </label>
          </div>
          <Field label="Notes" full hint={<CharCount value={form.notes} max={TEXT_MAX} />}>
            <input
              value={form.notes}
              onChange={(e) => set("notes", e.target.value)}
              placeholder="Hardware, quantization, server flags…"
              maxLength={TEXT_MAX}
            />
          </Field>
        </div>
        {result && (
          <div className="small" role="status">
            <TestLines result={result} metricsUrl={form.metrics_url} />
          </div>
        )}
        <div className="modal-foot items-center">
          <span className="small">
            Check from <Info text={AGENT_TEXT.checkFrom} />
          </span>
          <AgentSelect
            value={agentId}
            onChange={(id) => {
              setAgentId(id);
              if (id !== agentId) clearResult();
            }}
            ariaLabel="Check from agent"
            required={false}
            compact
          />
          <Button
            variant="outline"
            type="button"
            className="ml-auto"
            onClick={test}
            disabled={agentId === null || !form.base_url.trim() || result === "busy"}
            title={
              agentId === null
                ? PICK_AGENT
                : "Check these values without saving: model list, a tiny chat completion, and the metrics page"
            }
          >
            {result === "busy" ? "Testing…" : "Test"}
          </Button>
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <SaveButton clash={clash} />
        </div>
      </form>
    </Modal>
  );
}

export function EndpointsPage({ user }: { user: User }) {
  const { data, error, reload, setError } = useLoad(() => api<Endpoint[]>("/endpoints"), []);
  const dialog = useDialog();
  const [editing, setEditing] = useState<Endpoint | null | "new">(null);
  useAiPage("Endpoints");
  const reloadAll = () => {
    reload();
    announceEndpointsChanged();
  };
  const [tests, setTests] = useState<Record<number, TestResult | "busy">>({});
  const [testingAll, setTestingAll] = useState(false);
  const [checkAgent, setCheckAgent] = useState<number | null>(null); // checks run on an agent
  const canEdit = can(user, "tester");
  const [ticked, setTicked] = useState<Set<string | number>>(new Set()); // rows ticked for Delete selected

  async function test(endpoint: Endpoint) {
    setTests((t) => ({ ...t, [endpoint.id]: "busy" }));
    const result = await runTest(`/endpoints/${endpoint.id}/test`, checkAgent);
    setTests((t) => ({ ...t, [endpoint.id]: result }));
  }

  /** Test every endpoint at the same time. */
  async function testAll() {
    setTestingAll(true);
    await Promise.all((data ?? []).map(test));
    setTestingAll(false);
  }
  const results = Object.values(tests).filter((r): r is TestResult => r !== "busy");
  const allPassed = results.filter((r) => r.ok && r.chat_ok && r.metrics_ok).length;

  async function remove(endpoint: Endpoint) {
    const yes = await dialog.confirm({
      title: "Delete this endpoint?",
      message: `"${endpoint.name}" will be removed. Its past runs are kept.`,
      confirmLabel: "Delete",
      danger: true,
    });
    if (!yes) return;
    try {
      await api(`/endpoints/${endpoint.id}`, "DELETE");
      reloadAll();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  /** "http", "verified" or "not verified": shown, sorted and filtered the same way. */
  const tlsText = (e: Endpoint) =>
    !e.base_url.startsWith("https") ? "http" : e.tls_verify ? "verified" : "not verified";
  /** Test outcome as text, for sorting and filtering the Connection test column. */
  const testText = (e: Endpoint) => {
    const result = tests[e.id];
    if (!result) return "not tested";
    if (result === "busy") return "testing";
    return result.ok && result.chat_ok && result.metrics_ok ? "passed" : "failed";
  };

  const columns: Column<Endpoint>[] = [
    {
      key: "name",
      label: "Name",
      value: (e) => e.name,
      wrap: true,
      filterText: (e) => `${e.name} ${e.notes}`,
      render: (e) => (
        <>
          <b>{e.name}</b>
          {e.notes && (
            <div className="muted small clip-text" title={e.notes.slice(0, 500)}>
              {e.notes}
            </div>
          )}
        </>
      ),
    },
    {
      key: "base_url",
      label: "Base URL",
      value: (e) => e.base_url,
      render: (e) => (
        <span className="mono">
          {e.base_url}
          {e.has_api_key && <span className="muted"> · key set</span>}
        </span>
      ),
    },
    {
      key: "model",
      label: "Model",
      value: (e) => e.model || null,
      render: (e) =>
        e.model ? (
          <span className="mono clip-text" title={e.model}>
            {e.model}
          </span>
        ) : (
          <span className="muted">not set</span>
        ),
    },
    {
      key: "tls",
      label: "TLS",
      value: tlsText,
      render: (e) => (
        <span className="small">
          {tlsText(e) === "http" ? (
            <span className="muted">http</span>
          ) : e.tls_verify ? (
            "verified"
          ) : (
            <span className="badge warn" title="Certificate verification is switched off for this endpoint">
              ⚠ not verified
            </span>
          )}
        </span>
      ),
    },
    {
      key: "test",
      label: (
        <>
          Connection test
          <Info
            text={
              "Three checks:\n1. Models: the API lists its models.\n2. Chat: a tiny chat completion (8 tokens) answers.\n3. Metrics: the vLLM metrics page can be read.\nHover a result line to see a long error in full."
            }
          />
        </>
      ),
      value: testText,
      className: "test-col",
      render: (e) => {
        return (
          <div className="small">
            <TestLines result={tests[e.id]} metricsUrl={e.effective_metrics_url} />
          </div>
        );
      },
    },
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      render: (e) => (
        <div className="row justify-end">
          {canEdit && (
            <Button
              variant="outline"
              onClick={() => test(e)}
              disabled={checkAgent === null}
              title={checkAgent === null ? PICK_AGENT : undefined}
            >
              Test
            </Button>
          )}
          {canEdit && (
            <Button variant="outline" onClick={() => setEditing(e)}>
              Edit
            </Button>
          )}
          {can(user, "admin") && (
            <Button variant="danger" onClick={() => remove(e)}>
              Delete
            </Button>
          )}
        </div>
      ),
    },
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Endpoints</h1>
          <div className="muted">OpenAI-compatible servers to benchmark.</div>
        </div>
        <div className="row">
          {canEdit && (data?.length ?? 0) > 0 && (
            <div className="row gap-6" title="The agent that runs the connection tests">
              <span className="small">
                Check from <Info text={AGENT_TEXT.checkFrom} />
              </span>
              <AgentSelect value={checkAgent} onChange={setCheckAgent} ariaLabel="Check from agent" compact />
            </div>
          )}
          {canEdit && (data?.length ?? 0) > 0 && (
            <Button
              variant="outline"
              className="fixed-width-btn"
              onClick={testAll}
              disabled={testingAll || checkAgent === null}
              title={
                checkAgent === null
                  ? PICK_AGENT
                  : "Check every endpoint: model list, a tiny chat completion, and the metrics page"
              }
            >
              {testingAll ? "Testing all…" : "Test all endpoints"}
            </Button>
          )}
          {can(user, "admin") && (data?.length ?? 0) > 0 && (
            <MassDelete
              what="endpoint"
              items={(data ?? [])
                .filter((x) => ticked.has(x.id))
                .map((x) => ({ id: x.id, label: `#${x.id}-${x.name}` }))}
              remove={(id) => api(`/endpoints/${id}`, "DELETE")}
              onDone={() => {
                setTicked(new Set());
                reloadAll();
              }}
            />
          )}
          {canEdit && <Button onClick={() => setEditing("new")}>Add endpoint</Button>}
        </div>
      </div>
      {/* Always present, so the table never moves down when the first result arrives. */}
      <div className="muted small endpoint-summary">
        {testingAll
          ? "Testing all endpoints…"
          : results.length > 0
            ? `${allPassed} of ${results.length} tested endpoint${results.length === 1 ? "" : "s"} passed all three checks.`
            : "Not tested yet. Test checks the model list, a tiny chat completion and the metrics page."}
      </div>
      {dialog.node}
      <ErrorBox error={error} />
      <div className="card flush">
        {data && (
          <DataTable
            rows={data}
            columns={columns}
            rowKey={(e) => e.id}
            defaultSort={{ key: "name", desc: false }}
            storageKey="endpoints"
            selection={can(user, "admin") ? { selected: ticked, onChange: setTicked } : undefined}
            empty={<>No endpoints yet.{canEdit && " Add one to start benchmarking."}</>}
          />
        )}
      </div>
      {editing && (
        <EndpointForm
          endpoint={editing === "new" ? null : editing}
          endpoints={data ?? []}
          agentId={checkAgent}
          setAgentId={setCheckAgent}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            reloadAll();
          }}
        />
      )}
    </>
  );
}
