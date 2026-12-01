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
  if (!response.ok) {
    let message = response.statusText;
    try {
      const detail = (await response.json()).detail;
      // FastAPI validation errors come as a list of {loc, msg}.
      message = Array.isArray(detail)
        ? detail.map((d: { loc?: string[]; msg: string }) => `${d.loc?.slice(1).join(".")}: ${d.msg}`).join("; ")
        : detail || message;
    } catch {
      /* body was not JSON */
    }
    if (response.status === 401 && !path.startsWith("/auth/")) window.dispatchEvent(new Event("signed-out"));
    throw new ApiError(response.status, message);
  }
  return response.json();
}

/** Ask the API for a file (also with a POST body) and save it in the browser's downloads. */
export async function downloadFile(path: string, filename: string, method = "GET", body?: unknown): Promise<void> {
  const response = await fetch("/api" + path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  if (!response.ok) throw new ApiError(response.status, response.statusText);
  const link = document.createElement("a");
  link.href = URL.createObjectURL(await response.blob());
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
}

/** Endpoints were added, changed or deleted: lists kept open elsewhere (the AI assistant's) load again. */
export const ENDPOINTS_CHANGED = "endpoints-changed";
export const announceEndpointsChanged = () => window.dispatchEvent(new Event(ENDPOINTS_CHANGED));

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
