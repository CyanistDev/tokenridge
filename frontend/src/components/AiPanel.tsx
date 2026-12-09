// The AI assistant panel on the right of every page: endpoint, chat, questions and proposal cards.
import { FormEvent, KeyboardEvent, ReactNode, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { announceEndpointsChanged, api, can, ENDPOINTS_CHANGED } from "../api";
import { AiEvent, closeAi, isLocalUrl, openAi, pageForServer, streamTurn, takePrompt, useAi } from "../ai";
import { fmtDate } from "../format";
import { AiChat, AiChatDetail, AiMessage, AiTodoStep, Endpoint, User } from "../types";
import { ErrorBox } from "./Status";
import { SearchSelect } from "./SearchSelect";
import { useLoad } from "./useLoad";
import { Button } from "@/components/ui/button";

type Choice = number | "custom" | null;
type Custom = { base_url: string; model: string; api_key: string; tls_verify: boolean };
type Thinking = "default" | "on" | "off";
type LiveTool = { id: string; name: string; state: string; summary?: string };
type Live = { text: string; thinking: string; tools: LiveTool[] };

const CHOICE_KEY = "ai-endpoint";
const CHAT_KEY = "ai-chat";
const THINKING_KEY = "ai-thinking";
const EMPTY_LIVE: Live = { text: "", thinking: "", tools: [] };
const LAST_USED_KEY = "ai-last-used";
const IDLE_END_MS = 30 * 60 * 1000; // after this long unused, opening the panel starts a new chat
const STARTER_QUESTIONS = ["Analyze the latest run", "Create a test suite", "Create or schedule a run"];

function readStored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function store(key: string, value: string | null) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    /* private window: the choice is not remembered */
  }
}

/** One plain line for a step the assistant took ("Read run #70"). */
function stepLabel(name: string, args: Record<string, unknown> = {}): string {
  const ids = Array.isArray(args.run_ids) ? (args.run_ids as number[]).map((i) => `#${i}`).join(", ") : "";
  const labels: Record<string, string> = {
    list_runs: "Looked at the runs",
    list_items: `Looked at the ${String(args.kind ?? "list")
      .replace("_", " ")
      .replace("suites", "test suites")}`,
    get_run: `Read run #${args.run_id ?? ""}`,
    compare_runs: `Compared runs ${ids}`,
    list_suites: "Looked at the test suites",
    get_suite: `Read suite #${args.suite_id ?? ""}`,
    list_endpoints: "Looked at the endpoints",
    list_prompt_sets: "Looked at the prompt sets",
    get_prompt_set: `Read prompt set #${args.set_id ?? ""}`,
    list_planned_tests: "Looked at the planned tests",
    get_suite_defaults: "Read the suite defaults",
    app_help: `Read the help on ${String(args.topic ?? "").replace("_", " ")}`,
    test_endpoint: `Tested endpoint #${args.endpoint_id ?? ""}`,
    api_get: `Read ${String(args.path ?? "")}`,
    open_page: `Opened ${String(args.path ?? "")}`,
    start_new_chat: "Started a new chat",
    propose_suite: "Proposal for a suite",
    propose_run: "Proposal for a run",
    propose_endpoint: "Proposal for an endpoint",
    propose_prompt_set: "Proposal for a prompt set",
    propose_change: "Proposal for a change",
    ask_user: "Question for you",
    update_todo_list: "Updated the to-do list",
  };
  return labels[name] ?? name.replace(/_/g, " ");
}

/** A page of this app: one leading "/". The browser reads "//host" and "/\host" as another site. */
function isAppLink(href: string | undefined): href is string {
  return !!href && href.startsWith("/") && href[1] !== "/" && href[1] !== "\\";
}

/** The assistant's text: Markdown, links to app pages open in the app, all others in a new tab. */
function Answer({ text }: { text: string }) {
  const navigate = useNavigate();
  return (
    <div className="ai-md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) =>
            isAppLink(href) ? (
              <a
                href={href}
                onClick={(e) => {
                  e.preventDefault();
                  navigate(href);
                }}
              >
                {children}
              </a>
            ) : (
              <a href={href} target="_blank" rel="noreferrer noopener">
                {children}
              </a>
            ),
          table: ({ children }) => (
            <div className="ai-table">
              <table>{children}</table>
            </div>
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

function Thinking({ text, live }: { text: string; live?: boolean }) {
  if (!text.trim()) return null;
  return (
    <details className="ai-thinking">
      <summary>{live ? "Thinking…" : "Thoughts"}</summary>
      <div className="pre-wrap">{text}</div>
    </details>
  );
}

function Step({
  name,
  args,
  state,
  details,
}: {
  name: string;
  args?: Record<string, unknown>;
  state: string;
  details?: string;
}) {
  const mark = state === "running" ? "…" : state === "error" ? "✕" : "✓";
  const label = (
    <>
      <span className={"ai-step-mark" + (state === "error" ? " bad" : "")}>{mark}</span> {stepLabel(name, args)}
    </>
  );
  if (!details) return <div className="ai-step">{label}</div>;
  return (
    <details className="ai-step">
      <summary>{label}</summary>
      <pre className="ai-step-details">{details}</pre>
    </details>
  );
}

function QuestionCard({
  message,
  onAnswer,
  busy,
}: {
  message: AiMessage;
  onAnswer: (text: string) => void;
  busy: boolean;
}) {
  const question = message.question!;
  const open = message.state === "pending";
  const [picked, setPicked] = useState<string[]>([]);
  const toggle = (label: string) =>
    setPicked(picked.includes(label) ? picked.filter((p) => p !== label) : [...picked, label]);
  return (
    <div className={"ai-card" + (open ? "" : " answered")}>
      <div className="ai-card-title">{question.question}</div>
      <div className="ai-options">
        {question.options.map((option) =>
          question.multiple ? (
            <label key={option.label} className="ai-option check">
              <input
                type="checkbox"
                checked={picked.includes(option.label)}
                onChange={() => toggle(option.label)}
                disabled={!open || busy}
              />
              <span>
                <b>{option.label}</b>
                {option.explanation && <span className="muted"> {option.explanation}</span>}
              </span>
            </label>
          ) : (
            <button
              key={option.label}
              type="button"
              className="ai-option"
              disabled={!open || busy}
              onClick={() => onAnswer(option.label)}
            >
              <b>{option.label}</b>
              {option.explanation && <span className="muted">{option.explanation}</span>}
            </button>
          ),
        )}
      </div>
      {question.multiple && open && (
        <Button className="mt-8" disabled={!picked.length || busy} onClick={() => onAnswer(picked.join(", "))}>
          Send
        </Button>
      )}
      {open && <div className="muted small mt-8">Or type your own answer below.</div>}
    </div>
  );
}

function ProposalCard({
  message,
  busy,
  onConfirm,
  onCancel,
}: {
  message: AiMessage;
  busy: boolean;
  onConfirm: (name: string | null, apiKey: string | null) => void;
  onCancel: () => void;
}) {
  const navigate = useNavigate();
  const proposal = message.proposal!;
  const body = (proposal.body ?? {}) as Record<string, unknown>;
  const [name, setName] = useState(proposal.name_field ? String(body[proposal.name_field] ?? "") : "");
  const [apiKey, setApiKey] = useState("");
  const open = message.state === "pending";
  const openForm = () =>
    proposal.form &&
    navigate(proposal.form.kind === "suite" ? "/suites" : "/runs", {
      state: { aiForm: { kind: proposal.form.kind, data: { ...proposal.form.data, ...(name ? { name } : {}) } } },
    });
  const details =
    `${proposal.method} /api${proposal.path}` + (proposal.body ? "\n" + JSON.stringify(proposal.body, null, 2) : "");
  return (
    <div className={"ai-card proposal" + (open ? "" : " answered")}>
      <div className="ai-card-title">{proposal.title}</div>
      {proposal.action && (
        <div
          className={"ai-card-action" + (proposal.danger ? " danger" : "")}
          title="Written by the app, not by the AI"
        >
          {proposal.action}
        </div>
      )}
      {(proposal.facts?.length ?? 0) > 0 && (
        <ul className="ai-facts" title="Written by the app, not by the AI">
          {proposal.facts?.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      <ul className="ai-summary">
        {proposal.summary.filter(Boolean).map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      {proposal.name_field && (
        <label className="ai-field">
          Name
          <input value={name} onChange={(e) => setName(e.target.value)} disabled={!open || busy} maxLength={50} />
        </label>
      )}
      {proposal.api_key_field && open && (
        <label className="ai-field">
          API key (optional, not sent to the AI)
          <input
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            autoComplete="new-password"
            disabled={busy}
          />
        </label>
      )}
      <details className="ai-step">
        <summary>What will be sent</summary>
        <pre className="ai-step-details">{details.slice(0, 6000)}</pre>
      </details>
      {open ? (
        <div className="row mt-8">
          <Button
            variant={proposal.danger ? "destructive" : "default"}
            disabled={busy || (!!proposal.name_field && !name.trim())}
            onClick={() => onConfirm(proposal.name_field ? name.trim() : null, apiKey || null)}
          >
            Confirm
          </Button>
          {proposal.form && (
            <Button
              variant="outline"
              type="button"
              onClick={openForm}
              title="Open the form filled in, to check or change it before saving"
            >
              Open in form
            </Button>
          )}
          <Button variant="outline" type="button" onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
        </div>
      ) : (
        <div className="row mt-8">
          {message.state === "done" && <span className="ai-done">✓ Done</span>}
          {message.state === "failed" && <span className="ai-failed">✕ {message.result}</span>}
          {message.state === "cancelled" && <span className="muted">Cancelled</span>}
          {message.state === "skipped" && <span className="muted">Not confirmed</span>}
          {message.state === "done" && message.link && (
            <Button variant="outline" type="button" onClick={() => navigate(message.link!)}>
              Open
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** The plan of a longer request: finished steps ticked, the next one marked while the assistant works. */
function TodoCard({ steps, working }: { steps: AiTodoStep[]; working: boolean }) {
  const next = steps.findIndex((step) => !step.done);
  const done = steps.filter((step) => step.done).length;
  return (
    <div className="ai-todo">
      <div className="ai-todo-head">
        To-do{" "}
        <span className="muted">
          {done} of {steps.length} done
        </span>
      </div>
      <ol className="ai-todo-list">
        {steps.map((step, index) => {
          const state = step.done ? "done" : working && index === next ? "now" : "open";
          return (
            <li key={index} className={state}>
              <span className="ai-todo-mark">{state === "done" ? "✓" : state === "now" ? "…" : "○"}</span>
              {step.text}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** For every request: its newest to-do list, and the first list message where it is shown. */
function todoLists(messages: AiMessage[]) {
  const newest = new Map<number, AiTodoStep[]>();
  let first: number | null = null;
  for (const message of messages) {
    if (message.role === "user") first = null;
    else if (message.todo) {
      first ??= message.id;
      newest.set(first, message.todo);
    }
  }
  return newest;
}

/** The saved messages of a chat, in order. */
function Messages({
  messages,
  busy,
  onAnswer,
  onConfirm,
  onCancel,
}: {
  messages: AiMessage[];
  busy: boolean;
  onAnswer: (text: string) => void;
  onConfirm: (message: AiMessage, name: string | null, apiKey: string | null) => void;
  onCancel: (message: AiMessage) => void;
}) {
  const nodes: ReactNode[] = [];
  const todos = todoLists(messages);
  const lastTodo = [...todos.keys()].pop();
  for (const message of messages) {
    if (message.todo) {
      const steps = todos.get(message.id);
      if (steps) nodes.push(<TodoCard key={message.id} steps={steps} working={busy && message.id === lastTodo} />);
      continue;
    }
    if (message.role === "user") {
      nodes.push(
        <div key={message.id} className="ai-user">
          {message.content}
        </div>,
      );
    } else if (message.role === "assistant") {
      nodes.push(
        <div key={message.id} className="ai-assistant">
          <Thinking text={message.thinking ?? ""} />
          {message.content && <Answer text={message.content} />}
        </div>,
      );
    } else if (message.question) {
      nodes.push(<QuestionCard key={message.id} message={message} onAnswer={onAnswer} busy={busy} />);
    } else if (message.proposal) {
      nodes.push(
        <ProposalCard
          key={message.id}
          message={message}
          busy={busy}
          onConfirm={(name, key) => onConfirm(message, name, key)}
          onCancel={() => onCancel(message)}
        />,
      );
    } else {
      nodes.push(
        <Step
          key={message.id}
          name={message.name ?? ""}
          args={message.args}
          state={message.state ?? "done"}
          details={message.content}
        />,
      );
    }
  }
  return <>{nodes}</>;
}

/** Which endpoint the chat goes to: a saved one or a custom one (kept only in this tab). */
function EndpointPicker({
  endpoints,
  choice,
  onChoice,
  custom,
  onCustom,
  thinking,
  onThinking,
  allowCustom,
}: {
  endpoints: Endpoint[];
  choice: Choice;
  onChoice: (choice: Choice) => void;
  custom: Custom;
  onCustom: (custom: Custom) => void;
  thinking: Thinking;
  onThinking: (thinking: Thinking) => void;
  /** Only testers and admins: a custom address makes the server send requests there. */
  allowCustom: boolean;
}) {
  const customOption = {
    value: "custom",
    label: "Custom endpoint (not saved)…",
    detail: "Type a URL, model and key for this tab",
  };
  const options = [
    ...endpoints.map((e) => ({
      value: e.id,
      label: e.name,
      detail: (e.ai_default ? "Default · " : "") + (e.ai_only ? "Assistant only · " : "") + (e.model || e.base_url),
    })),
    ...(allowCustom ? [customOption] : []),
  ];
  const chosen = typeof choice === "number" ? endpoints.find((e) => e.id === choice) : undefined;
  const url = choice === "custom" ? custom.base_url : chosen?.base_url;
  let host = "";
  try {
    host = url ? new URL(url).host : "";
  } catch {
    host = "";
  }
  return (
    <div className="ai-endpoint">
      <div className="row nowrap">
        <div className="grow">
          <SearchSelect
            options={options}
            value={choice}
            onChange={(v) => onChoice(v === "custom" ? "custom" : typeof v === "number" ? v : null)}
            placeholder="Choose an endpoint…"
            ariaLabel="Endpoint for the assistant"
          />
        </div>
        <SearchSelect
          compact
          options={[
            { value: "default", label: "Thinking: auto", detail: "The model's own default" },
            { value: "on", label: "Thinking: on", detail: "Slower, better for hard questions" },
            { value: "off", label: "Thinking: off", detail: "Faster answers" },
          ]}
          value={thinking}
          onChange={(v) => onThinking((v as Thinking) ?? "default")}
          ariaLabel="Thinking"
          title="Whether the model thinks before answering (models that support it)"
        />
      </div>
      {choice === "custom" && (
        <div className="ai-custom">
          <input
            placeholder="Base URL, for example http://host:8000/v1"
            value={custom.base_url}
            onChange={(e) => onCustom({ ...custom, base_url: e.target.value })}
          />
          <div className="row nowrap">
            <input
              className="grow"
              placeholder="Model (blank = the server's first)"
              value={custom.model}
              onChange={(e) => onCustom({ ...custom, model: e.target.value })}
            />
            <input
              className="grow"
              type="password"
              placeholder="API key (optional)"
              autoComplete="new-password"
              value={custom.api_key}
              onChange={(e) => onCustom({ ...custom, api_key: e.target.value })}
            />
          </div>
          <label className="row small">
            <input
              type="checkbox"
              checked={!custom.tls_verify}
              onChange={(e) => onCustom({ ...custom, tls_verify: !e.target.checked })}
            />
            Do not check the HTTPS certificate (test servers only)
          </label>
        </div>
      )}
      {host &&
        (isLocalUrl(url!) ? (
          <div className="muted small">Chats go to {host}.</div>
        ) : (
          <div className="ai-warn small">
            {host} is outside your network: what the assistant reads for you (run results, settings) is sent there.
          </div>
        ))}
    </div>
  );
}

export function AiPanel({ user }: { user: User }) {
  const ai = useAi();
  const navigate = useNavigate();
  const endpoints = useLoad(() => api<Endpoint[]>("/endpoints"), [], 0, "endpoints");
  // Read again only when endpoints change (no polling): the panel stays open while pages change.
  useEffect(() => {
    window.addEventListener(ENDPOINTS_CHANGED, endpoints.reload);
    return () => window.removeEventListener(ENDPOINTS_CHANGED, endpoints.reload);
  }, [endpoints.reload]);
  const allowCustom = can(user, "tester");
  const [choice, setChoice] = useState<Choice>(() => {
    const saved = readStored(CHOICE_KEY);
    return saved === "custom" ? "custom" : saved ? Number(saved) : null;
  });
  const [custom, setCustom] = useState<Custom>({ base_url: "", model: "", api_key: "", tls_verify: true });
  const [thinking, setThinking] = useState<Thinking>(() => (readStored(THINKING_KEY) as Thinking) || "default");
  const [chatId, setChatId] = useState<number | null>(() => Number(readStored(CHAT_KEY)) || null);
  const [chat, setChat] = useState<AiChatDetail | null>(null);
  const [history, setHistory] = useState<AiChat[] | null>(null);
  const [live, setLive] = useState<Live>(EMPTY_LIVE);
  const [notes, setNotes] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState("");
  const abort = useRef<AbortController | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const jumpToEnd = useRef(false);
  const [followUps, setFollowUps] = useState<{ messageId: number | null; questions: string[] }>({
    messageId: null,
    questions: [],
  });

  // 1. No endpoint chosen yet: the one marked "Default for the AI assistant" (if any).
  useEffect(() => {
    const all = endpoints.data;
    if (!all) return;
    const known = (choice === "custom" && allowCustom) || all.some((e) => e.id === choice);
    if (!known) setChoice(all.find((e) => e.ai_default)?.id ?? null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the endpoints load; picking another endpoint must not run it again
  }, [endpoints.data]);
  useEffect(() => store(CHOICE_KEY, choice === null ? null : String(choice)), [choice]);
  useEffect(() => store(THINKING_KEY, thinking), [thinking]);
  useEffect(() => store(CHAT_KEY, chatId === null ? null : String(chatId)), [chatId]);

  // 2. The last chat comes back when the panel opens, scrolled to its end; after 30 minutes unused a new
  //    chat starts instead (an old one can still be opened from History).
  function markUsed() {
    store(LAST_USED_KEY, String(Date.now()));
  }
  function unusedTooLong() {
    return Date.now() - Number(readStored(LAST_USED_KEY) || 0) > IDLE_END_MS;
  }
  async function loadChat(id: number | null) {
    if (id === null) return setChat(null);
    try {
      setChat(await api<AiChatDetail>(`/ai/chats/${id}`));
    } catch {
      setChatId(null);
      setChat(null);
    }
  }
  useEffect(() => {
    if (!ai.open) return;
    if (chatId !== null && unusedTooLong()) return newChat();
    jumpToEnd.current = true;
    loadChat(chatId);
  }, [chatId, ai.open]);

  // 3. A question sent from a page's "Ask AI" button.
  useEffect(() => {
    if (ai.open && ai.prompt && !busy) {
      const prompt = ai.prompt;
      takePrompt();
      send(prompt);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per question handed over (no button passes one today; Ask AI only opens the panel)
  }, [ai.open, ai.prompt]);

  // 4. Keep the newest message in view while it is written.
  useEffect(() => {
    const box = list.current;
    if (!box) return;
    const nearEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 160;
    if (nearEnd || (jumpToEnd.current && chat)) box.scrollTop = box.scrollHeight;
    if (chat) jumpToEnd.current = false;
  }, [chat, live, followUps]);

  // 5. Short next requests under the last answer, written by the model after the turn.
  async function loadFollowUps(id: number) {
    const endpoint = endpointBody();
    if (!endpoint) return;
    try {
      const found = await api<{ message_id: number | null; questions: string[] }>(
        `/ai/chats/${id}/follow-ups`,
        "POST",
        { endpoint, page: pageForServer() },
      );
      setFollowUps({ messageId: found.message_id, questions: found.questions });
    } catch {
      setFollowUps({ messageId: null, questions: [] });
    }
  }

  function endpointBody() {
    if (choice === "custom") return custom;
    return choice === null ? null : { endpoint_id: choice };
  }

  function turnBody() {
    return {
      endpoint: endpointBody(),
      page: pageForServer(),
      thinking: thinking === "default" ? null : thinking === "on",
    };
  }

  /** Run one streamed turn and show it as it comes. */
  async function stream(id: number, path: string, body: unknown) {
    setBusy(true);
    markUsed();
    setError("");
    setNotes([]);
    setFollowUps({ messageId: null, questions: [] });
    setLive(EMPTY_LIVE);
    let startNew = false;
    const controller = new AbortController();
    abort.current = controller;
    const onEvent = (event: AiEvent) => {
      if (event.type === "text") setLive((l) => ({ ...l, text: l.text + event.delta }));
      else if (event.type === "thinking") setLive((l) => ({ ...l, thinking: l.thinking + event.delta }));
      else if (event.type === "tool")
        setLive((l) => ({ ...l, tools: [...l.tools.filter((t) => t.id !== event.id), event] }));
      else if (event.type === "step" || event.type === "card") {
        setLive(EMPTY_LIVE);
        loadChat(id);
      } else if (event.type === "navigate") navigate(event.path);
      else if (event.type === "new_chat") startNew = true;
      else if (event.type === "warning") setNotes((n) => [...n, event.text]);
      else if (event.type === "error") setError(event.text);
    };
    try {
      await streamTurn(path, body, onEvent, controller.signal);
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError((e as Error).message);
    } finally {
      abort.current = null;
      setBusy(false);
      setLive(EMPTY_LIVE);
      markUsed();
      if (startNew) newChat();
      else {
        await loadChat(id);
        loadFollowUps(id);
      }
    }
  }

  async function send(message: string) {
    const clean = message.trim();
    if (!clean || busy) return;
    if (!endpointBody()) return setError("Choose an endpoint for the assistant first.");
    if (choice === "custom" && !custom.base_url.trim()) return setError("Type the custom endpoint's URL first.");
    let id = chatId;
    markUsed();
    try {
      if (id === null) {
        id = (await api<AiChat>("/ai/chats", "POST")).id;
        setChatId(id);
      }
    } catch (e) {
      return setError((e as Error).message);
    }
    setText("");
    // Show the message at once, before the server saves it.
    setChat((c) => ({
      ...(c ?? { id: id!, title: "", created_at: "", updated_at: "", answering: true }),
      messages: [...(c?.messages ?? []), { id: -1, role: "user", content: clean, created_at: "" }],
    }));
    await stream(id, `/chats/${id}/messages`, { ...turnBody(), text: clean });
  }

  async function confirm(message: AiMessage, name: string | null, apiKey: string | null) {
    if (!chatId || busy) return;
    if (!endpointBody()) return setError("Choose an endpoint for the assistant first.");
    await stream(chatId, `/chats/${chatId}/proposals/${message.id}/confirm`, { ...turnBody(), name, api_key: apiKey });
    announceEndpointsChanged(); // the confirmed card may have added or changed one
  }

  async function cancel(message: AiMessage) {
    if (!chatId) return;
    await api(`/ai/chats/${chatId}/proposals/${message.id}/cancel`, "POST").catch((e) => setError(e.message));
    loadChat(chatId);
  }

  function newChat() {
    abort.current?.abort();
    setChatId(null);
    setChat(null);
    setHistory(null);
    setError("");
    setNotes([]);
  }

  async function showHistory() {
    if (history) return setHistory(null);
    try {
      setHistory(await api<AiChat[]>("/ai/chats"));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function removeChat(id: number) {
    try {
      await api(`/ai/chats/${id}`, "DELETE");
      setHistory((h) => h?.filter((c) => c.id !== id) ?? null);
      if (id === chatId) newChat();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    send(text);
  }
  function keyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      send(text);
    }
  }

  if (!ai.open) return null;
  const messages = chat?.messages ?? [];
  const last = messages[messages.length - 1];
  const nextQuestions =
    busy || !last ? [] : last.id === followUps.messageId ? followUps.questions : (last.follow_ups ?? []);
  const shown = messages.length === 0 && !busy ? STARTER_QUESTIONS : nextQuestions;
  const noEndpoints = endpoints.data && endpoints.data.length === 0;

  return (
    <aside className="ai-panel" aria-label="AI assistant">
      <div className="ai-head">
        <div className="ai-title">
          <SparkIcon /> AI assistant
        </div>
        <div className="row nowrap gap-4">
          <button className="ai-head-btn small" onClick={showHistory} title="Earlier chats">
            {history ? "Back" : "History"}
          </button>
          <button className="ai-head-btn small" onClick={newChat} disabled={busy} title="Start a new, empty chat">
            New chat
          </button>
          <Button variant="ghost" size="sm" onClick={closeAi} title="Close the assistant (the chat is kept)">
            ✕
          </Button>
        </div>
      </div>
      <EndpointPicker
        endpoints={endpoints.data ?? []}
        choice={choice}
        onChoice={setChoice}
        custom={custom}
        onCustom={setCustom}
        thinking={thinking}
        onThinking={setThinking}
        allowCustom={allowCustom}
      />
      {noEndpoints && choice !== "custom" && (
        <div className="ai-warn small ai-no-endpoint">
          No endpoint is added yet, so the assistant has no model to talk to.{" "}
          {allowCustom ? (
            <>
              Add one on the <Link to="/endpoints">Endpoints</Link> page, or{" "}
              <Button variant="link" type="button" onClick={() => setChoice("custom")}>
                use a custom endpoint
              </Button>
              .
            </>
          ) : (
            "Ask a tester or admin to add one."
          )}
        </div>
      )}
      {history ? (
        <div className="ai-list">
          {history.length === 0 && <div className="muted">No chats yet.</div>}
          {history.map((c) => (
            <div key={c.id} className={"ai-history-row" + (c.id === chatId ? " current" : "")}>
              <Button
                variant="ghost"
                className="grow text-left"

                onClick={() => {
                  markUsed();
                  setChatId(c.id);
                  setHistory(null);
                }}
              >
                <span className="ai-history-title">{c.title}</span>
                <span className="muted small">{fmtDate(c.updated_at, "short")}</span>
              </Button>
              <Button variant="ghost" size="sm" onClick={() => removeChat(c.id)} title="Delete this chat">
                Delete
              </Button>
            </div>
          ))}
        </div>
      ) : (
        <div className="ai-list" ref={list}>
          {messages.length === 0 && !busy && (
            <div className="ai-intro">
              <p>
                Ask about your runs, suites and endpoints, or let the assistant set up a test with you. It can do what
                your role ({user.role}) allows, and asks you to confirm before it creates or changes anything.
              </p>
            </div>
          )}
          <Messages messages={messages} busy={busy} onAnswer={send} onConfirm={confirm} onCancel={cancel} />
          {busy && (
            <div className="ai-assistant">
              <Thinking text={live.thinking} live={!live.text} />
              {live.tools.map((t) => (
                <Step key={t.id} name={t.name} state={t.state} />
              ))}
              {live.text ? (
                <Answer text={live.text} />
              ) : (
                !live.thinking && <div className="muted ai-wait">Working…</div>
              )}
            </div>
          )}
          {notes.map((note) => (
            <div key={note} className="ai-warn small">
              {note}
            </div>
          ))}
          <ErrorBox error={error} />
        </div>
      )}
      {!history && (
        <div className="ai-foot">
          {shown.length > 0 && (
            <div className="ai-suggestions">
              {shown.map((s) => (
                <button key={s} type="button" className="ai-chip" onClick={() => send(s)}>
                  {s}
                </button>
              ))}
            </div>
          )}
          <form className="ai-compose" onSubmit={submit}>
            <textarea
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={keyDown}
              placeholder="Ask anything… (Enter sends, Shift+Enter for a new line)"
              rows={2}
              maxLength={20000}
              aria-label="Message to the assistant"
            />
            {busy ? (
              <Button variant="outline" type="button" onClick={() => abort.current?.abort()} title="Stop the answer">
                Stop
              </Button>
            ) : (
              <Button disabled={!text.trim()}>Send</Button>
            )}
          </form>
        </div>
      )}
    </aside>
  );
}

/** The assistant's icon (sparkles). */
export function SparkIcon({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M12 3l1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8zM19 15l.8 2.2 2.2.8-2.2.8L19 21l-.8-2.2-2.2-.8 2.2-.8zM5 3.5l.6 1.4 1.4.6-1.4.6L5 7.5l-.6-1.4L3 5.5l1.4-.6z" />
    </svg>
  );
}

/** "Ask AI" button for page headers and form windows: opens the panel (with a question, if given). */
export function AskAiButton({ prompt, label = "Ask AI" }: { prompt?: string; label?: string }) {
  const ai = useAi();
  return (
    <button
      type="button"
      className="ai-ask"
      onClick={() => (ai.open && !prompt ? closeAi() : openAi(prompt))}
      title="Open the AI assistant on the right"
    >
      <SparkIcon size={16} /> {label}
    </button>
  );
}
