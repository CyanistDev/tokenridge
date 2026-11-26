import { FormEvent, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, NavLink, Navigate, Route, Routes } from "react-router-dom";
import { api, basicHeader, can } from "./api";
import { DOCS_URL } from "./constants";
import { User } from "./types";
import { ErrorBox, Field } from "./components";
import { ComparePage } from "./pages/Compare";
import { EndpointsPage } from "./pages/Endpoints";
import { PlannedPage } from "./pages/Planned";
import { RunDetailPage } from "./pages/RunDetail";
import { RunsPage } from "./pages/Runs";
import { SuitesPage } from "./pages/Suites";
import { SettingsPage } from "./pages/Settings";
import { AccessPage } from "./pages/Access";
import { AboutPage } from "./pages/About";
import { AiPanel, SparkIcon } from "./components/AiPanel";
import { toggleAi, useAi } from "./ai";
import "./styles.css";

type Theme = "system" | "light" | "dark";
const THEME_NAMES: Record<Theme, string> = { system: "Auto theme", light: "Light theme", dark: "Dark theme" };
const THEME_ICONS: Record<Theme, string> = {
  system: "M4 5h16v11H4zM9 20h6M12 16v4", // screen
  light:
    "M12 4v2M12 18v2M4 12h2M18 12h2M6.3 6.3l1.4 1.4M16.3 16.3l1.4 1.4M6.3 17.7l1.4-1.4M16.3 7.7l1.4-1.4M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z", // sun
  dark: "M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z", // moon
};
const ROLE_NAMES: Record<string, string> = { none: "No access", reader: "Reader", tester: "Tester", admin: "Admin" };

/** "Alice Test" -> "AT", "admin" -> "AD". */
function initials(name: string): string {
  const parts = name.trim().split(/\s+/);
  return (parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : name.slice(0, 2)).toUpperCase();
}

function Icon({ d }: { d: string }) {
  return (
    <svg
      width="18"
      height="18"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={d} />
    </svg>
  );
}

function Logo() {
  return (
    <div className="brand">
      <img className="brand-mark" src="/icon.png" alt="" width={30} height={30} />
      TokenRidge
    </div>
  );
}

function LoginPage({ onLogin }: { onLogin: (user: User) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  // An SSO error comes back in the address as ?sso_error=...
  const [error, setError] = useState(() => new URLSearchParams(window.location.search).get("sso_error") ?? "");
  const [busy, setBusy] = useState(false);
  const [providers, setProviders] = useState<{ sso: boolean; sso_label: string } | null>(null);
  useEffect(() => {
    api("/auth/providers")
      .then(setProviders)
      .catch(() => {});
    if (window.location.search.includes("sso_error")) window.history.replaceState(null, "", "/");
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      onLogin(await api<User>("/auth/login", "POST", undefined, basicHeader(username, password)));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-page">
      <form className="card login-card stack" onSubmit={submit}>
        <div>
          <Logo />
          <div className="muted">Benchmark OpenAI-compatible endpoints</div>
        </div>
        <ErrorBox error={error} />
        <Field label="Username">
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoFocus
            autoComplete="username"
            required
          />
        </Field>
        <Field label="Password">
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            required
          />
        </Field>
        <button className="primary justify-center" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
        {providers?.sso && (
          <>
            <div className="divider">
              <span>or</span>
            </div>
            <a className="btn justify-center" href="/api/auth/sso/login">
              {providers.sso_label}
            </a>
          </>
        )}
      </form>
    </div>
  );
}

function App() {
  const [user, setUser] = useState<User | null>(null);
  const ai = useAi();
  const [checked, setChecked] = useState(false);

  useEffect(() => {
    api<User>("/auth/me")
      .then(setUser)
      .catch(() => {})
      .finally(() => setChecked(true));
    const signedOut = () => setUser(null);
    window.addEventListener("signed-out", signedOut);
    return () => window.removeEventListener("signed-out", signedOut);
  }, []);

  // Theme: "system" follows the operating system; light/dark are stored in the browser.
  const [theme, setTheme] = useState<Theme>(() => (localStorage.getItem("theme") as Theme) || "system");
  useEffect(() => {
    if (theme === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = theme;
    localStorage.setItem("theme", theme);
  }, [theme]);
  const cycleTheme = () => setTheme(theme === "system" ? "light" : theme === "light" ? "dark" : "system");

  if (!checked) return null;
  if (!user) return <LoginPage onLogin={setUser} />;

  // SSO users go on to the provider's sign-out page, which sends them back to the login page.
  const logout = () =>
    api<{ redirect?: string | null }>("/auth/logout", "POST")
      .then((result) => {
        if (result.redirect) window.location.assign(result.redirect);
        else setUser(null);
      })
      .catch(() => setUser(null));
  if (user.role === "none") {
    // Signed in (usually by SSO) but not in any group with a permission yet.
    return (
      <div className="login-page">
        <div className="card login-card stack">
          <Logo />
          <div>
            <b>You are signed in as {user.display_name || user.username}, but have no access yet.</b>
          </div>
          <div className="muted">
            An admin has to add you to a group, or give you a role on the Access page.
            {user.source === "sso" && " If your company groups change, sign out and in again."}
          </div>
          <button onClick={logout}>Sign out</button>
        </div>
      </div>
    );
  }
  const link = ({ isActive }: { isActive: boolean }) => "nav-link" + (isActive ? " active" : "");

  return (
    <div className={"shell" + (ai.open ? " ai-open" : "")}>
      <nav className="sidebar">
        <div className="brand-row">
          <Logo />
          {/* The guide (setup and use) lives outside the app, on its own site. */}
          <a className="docs-btn" href={DOCS_URL} target="_blank" rel="noreferrer" title="Open the guide in a new tab">
            Docs ↗
          </a>
        </div>
        <button
          className={"ai-open-btn" + (ai.open ? " active" : "")}
          onClick={toggleAi}
          aria-pressed={ai.open}
          title="Open or close the AI assistant on the right"
        >
          <SparkIcon size={14} />
          Open AI assistant
        </button>
        <hr className="nav-divider" />
        <NavLink to="/runs" className={link}>
          <Icon d="M4 19V5m0 14h16M8 15l3-4 3 2 4-6" />
          Runs
        </NavLink>
        <NavLink to="/planned" className={link}>
          <Icon d="M7 3v3M17 3v3M4 9h16M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zM12 12.5v3l2 1.2" />
          Planned
        </NavLink>
        <NavLink to="/suites" className={link}>
          <Icon d="M9 5h10M9 12h10M9 19h10M4.5 5h.01M4.5 12h.01M4.5 19h.01" />
          Test suites
        </NavLink>
        <NavLink to="/endpoints" className={link}>
          <Icon d="M4 6h16v5H4zM4 13h16v5H4zM7.5 8.5h.01M7.5 15.5h.01" />
          Endpoints
        </NavLink>
        {can(user, "admin") && (
          <NavLink to="/access" className={link}>
            <Icon d="M16 19v-1a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v1M9.5 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM21 19v-1a4 4 0 0 0-3-3.9M15 4.1a3 3 0 0 1 0 5.8" />
            Access
          </NavLink>
        )}
        {can(user, "admin") && (
          <NavLink to="/settings" className={link}>
            <Icon d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6zM9.5 12l2 2 3.5-4" />
            Settings
          </NavLink>
        )}
        <div className="sidebar-foot">
          {/* Who is signed in: initials, name, permission and how they signed in. */}
          <div
            className="user-card"
            title={user.groups.length ? `Groups: ${user.groups.join(", ")}` : "Not in any group"}
          >
            <span className="avatar" aria-hidden="true">
              {initials(user.display_name || user.username)}
            </span>
            <span className="user-meta">
              <span className="user-name">{user.display_name || user.username}</span>
              <span className="user-sub">
                {ROLE_NAMES[user.role]} · {user.source === "sso" ? "SSO" : "local account"}
              </span>
            </span>
          </div>
          <div className="foot-actions">
            <button
              className="foot-btn"
              onClick={cycleTheme}
              title="Switch between automatic (follows your system), light and dark"
            >
              <Icon d={THEME_ICONS[theme]} />
              {THEME_NAMES[theme]}
            </button>
            <NavLink to="/about" className="foot-btn" title="Who made TokenRidge, version and licence">
              <Icon d="M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8h.01" />
              About
            </NavLink>
            <button className="foot-btn" onClick={logout} title="Sign out of TokenRidge">
              <Icon d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 17l5-5-5-5M15 12H4" />
              Sign out
            </button>
          </div>
        </div>
      </nav>
      <main className="main">
        <Routes>
          <Route path="/runs" element={<RunsPage user={user} />} />
          <Route path="/runs/:id" element={<RunDetailPage user={user} />} />
          <Route path="/compare" element={<ComparePage />} />
          <Route path="/planned" element={<PlannedPage user={user} />} />
          <Route path="/suites" element={<SuitesPage user={user} />} />
          <Route path="/endpoints" element={<EndpointsPage user={user} />} />
          {can(user, "admin") && <Route path="/settings" element={<SettingsPage />} />}
          {can(user, "admin") && <Route path="/access" element={<AccessPage me={user} />} />}
          <Route path="/about" element={<AboutPage />} />
          <Route path="*" element={<Navigate to="/runs" replace />} />
        </Routes>
      </main>
      <AiPanel user={user} />
    </div>
  );
}

// TanStack Query keeps the data pages load (see useLoad in components.tsx).
const queryClient = new QueryClient();
createRoot(document.getElementById("root")!).render(
  <QueryClientProvider client={queryClient}>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </QueryClientProvider>,
);
