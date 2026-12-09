// Talking to the server: fetch wrapper, file downloads, sign-in header, role checks.
import { Role, User } from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T = any>(
  path: string,
  method = "GET",
  body?: unknown,
  headers: Record<string, string> = {},
): Promise<T> {
  const response = await fetch("/api" + path, {
    method,
    headers: { ...(body !== undefined ? { "Content-Type": "application/json" } : {}), ...headers },
    body: body !== undefined ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  const answer = await answerOf<T>(response, path);
  if (method !== "GET") announceIfShared(path);
  return answer;
}

/** Lists that parts of a page share (useLoad's share): a change to one marks the shared copy old, so the
 *  next part that shows it reads it again (main.tsx). */
export const SHARED_LISTS_CHANGED = "shared-lists-changed";
const SHARED_LISTS = ["/prompt-sets", "/endpoints"];
function announceIfShared(path: string) {
  if (SHARED_LISTS.some((list) => path.startsWith(list))) window.dispatchEvent(new Event(SHARED_LISTS_CHANGED));
}

/** Send a file as the request body (a picture for a prompt), with its own type. */
export async function uploadFile<T = unknown>(path: string, file: Blob): Promise<T> {
  const response = await fetch("/api" + path, {
    method: "POST",
    headers: { "Content-Type": file.type || "application/octet-stream" },
    body: file,
    credentials: "same-origin",
  });
  return answerOf<T>(response, path);
}

async function answerOf<T>(response: Response, path: string): Promise<T> {
  if (!response.ok) {
    const message = await errorText(response);
    if (response.status === 401 && !path.startsWith("/auth/")) window.dispatchEvent(new Event("signed-out"));
    throw new ApiError(response.status, message);
  }
  return response.json();
}

/** The server's reason for an error answer (FastAPI's detail), or the status text. */
async function errorText(response: Response): Promise<string> {
  try {
    const detail = (await response.json()).detail;
    // FastAPI validation errors come as a list of {loc, msg}.
    return Array.isArray(detail)
      ? detail.map((d: { loc?: string[]; msg: string }) => `${d.loc?.slice(1).join(".")}: ${d.msg}`).join("; ")
      : detail || response.statusText;
  } catch {
    return response.statusText; // body was not JSON
  }
}

/** The file name the server gave (filename* of Content-Disposition), e.g. a .zip in place of a .jsonl. */
function serverFilename(response: Response): string | undefined {
  const match = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get("Content-Disposition") ?? "");
  return match ? decodeURIComponent(match[1]) : undefined;
}

/** Ask the API for a file (also with a POST body) and save it in the browser's downloads. */
export async function downloadFile(path: string, filename: string, method = "GET", body?: unknown): Promise<void> {
  const response = await fetch("/api" + path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  if (!response.ok) throw new ApiError(response.status, await errorText(response));
  const link = document.createElement("a");
  link.href = URL.createObjectURL(await response.blob());
  link.download = serverFilename(response) ?? filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
}

/** Endpoints were added, changed or deleted: lists kept open elsewhere (the AI assistant's) load again. */
export const ENDPOINTS_CHANGED = "endpoints-changed";
export const announceEndpointsChanged = () => {
  window.dispatchEvent(new Event(ENDPOINTS_CHANGED));
  window.dispatchEvent(new Event(SHARED_LISTS_CHANGED)); // an AI card may also have added a prompt set
};

/** Save text the page already has as a file in the browser's downloads. */
export function saveTextFile(text: string, filename: string): void {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
}

/** Credentials go to the server as an HTTP Basic auth header. */
export function basicHeader(username: string, password: string): Record<string, string> {
  const bytes = new TextEncoder().encode(`${username}:${password}`);
  let binary = "";
  bytes.forEach((b) => (binary += String.fromCharCode(b)));
  return { Authorization: "Basic " + btoa(binary) };
}

const RANK: Record<Role, number> = { none: -1, reader: 0, tester: 1, admin: 2 };

export const can = (user: User | null, role: Role) => !!user && RANK[user.role] >= RANK[role];
