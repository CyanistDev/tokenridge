// AI assistant: the panel's shared state (open or closed, the page the user is on, an open form)
// and the streamed answer from the server.
import { useEffect, useSyncExternalStore } from "react";
import { ApiError } from "./api";

/** The page the user is on, told to the assistant. */
export type AiPage = { title: string };
/** An unsaved form open on the page (suite window, New run window), told to the assistant. */
export type AiForm = { kind: "suite" | "run"; title: string; values: unknown };

type AiState = { open: boolean; page: AiPage | null; form: AiForm | null; prompt: string | null };

const OPEN_KEY = "ai-open";
let state: AiState = { open: readOpen(), page: null, form: null, prompt: null };
const listeners = new Set<() => void>();

function readOpen(): boolean {
  try {
    return localStorage.getItem(OPEN_KEY) === "1";
  } catch {
    return false;
  }
}

function setState(changes: Partial<AiState>) {
  state = { ...state, ...changes };
  if ("open" in changes) {
    try {
      localStorage.setItem(OPEN_KEY, state.open ? "1" : "0");
    } catch {
      /* private window: the panel just does not stay open after a reload */
    }
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The assistant's shared state, for the panel and the buttons that open it. */
export function useAi(): AiState {
  return useSyncExternalStore(subscribe, () => state);
}

/** Open the panel; with a prompt, the panel sends it as the user's message. */
export function openAi(prompt?: string) {
  setState({ open: true, prompt: prompt ?? null });
}
export const closeAi = () => setState({ open: false });
export const toggleAi = () => setState({ open: !state.open });
export const takePrompt = () => setState({ prompt: null });

/** A page tells the assistant where the user is. */
export function useAiPage(title: string) {
  useEffect(() => {
    const page = { title };
    setState({ page });
    return () => {
      if (state.page === page) setState({ page: null });
    };
  }, [title]);
}

/** A form window tells the assistant its current, unsaved values while it is open. */
export function useAiForm(form: AiForm) {
  const values = JSON.stringify(form.values);
  useEffect(() => {
    setState({ form });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the form object is new on every render; its values are compared as text, so the assistant is told only when they change
  }, [values, form.title]);
  useEffect(
    () => () => {
      setState({ form: null });
    },
    [],
  );
}

/** What the server is told about the page with every message. */
export function pageForServer() {
  return {
    title: state.form ? `${state.page?.title ?? ""} › ${state.form.title}` : (state.page?.title ?? ""),
    path: window.location.pathname + window.location.search,
    time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    form: state.form ? { kind: state.form.kind, values: state.form.values } : undefined,
  };
}

/** An event of a streamed turn (see backend/app/ai.py). */
export type AiEvent =
  | { type: "text" | "thinking"; delta: string }
  | { type: "tool"; id: string; name: string; state: string; summary?: string }
  | { type: "step" | "card" | "new_chat" | "done" }
  | { type: "navigate"; path: string }
  | { type: "warning" | "error"; text: string };

/** POST to the assistant and read the Server-Sent Events of the turn as they come. */
export async function streamTurn(
  path: string,
  body: unknown,
  onEvent: (event: AiEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const response = await fetch("/api/ai" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    credentials: "same-origin",
    signal,
  });
  if (!response.ok || !response.body) {
    let message = response.statusText;
    try {
      const detail = (await response.json()).detail;
      message = Array.isArray(detail) ? detail.map((d: { msg: string }) => d.msg).join("; ") : detail || message;
    } catch {
      /* body was not JSON */
    }
    if (response.status === 401) window.dispatchEvent(new Event("signed-out"));
    throw new ApiError(response.status, message);
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    // Events are separated by a blank line; each one is "data: {json}".
    let end = buffer.indexOf("\n\n");
    while (end >= 0) {
      const line = buffer.slice(0, end).trim();
      buffer = buffer.slice(end + 2);
      if (line.startsWith("data:")) onEvent(JSON.parse(line.slice(5)));
      end = buffer.indexOf("\n\n");
    }
  }
}

/** True for servers on this PC or the local network: chats with them do not leave it. */
export function isLocalUrl(url: string): boolean {
  try {
    const host = new URL(url).hostname;
    return (
      host === "localhost" ||
      host.endsWith(".internal") ||
      host.endsWith(".local") ||
      /^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host) ||
      !host.includes(".")
    );
  } catch {
    return false;
  }
}
