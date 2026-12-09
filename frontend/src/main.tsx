import { FormEvent, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, NavLink, Navigate, Route, Routes } from "react-router";
import { api, basicHeader, can, SHARED_LISTS_CHANGED } from "./api";
import { DOCS_URL } from "./constants";
import { User } from "./types";
import { ErrorBox, Field, useDialog } from "./components";
import { ComparePage } from "./pages/Compare";
import { EndpointsPage } from "./pages/Endpoints";
import { PlannedPage } from "./pages/Planned";
import { RunDetailPage } from "./pages/RunDetail";
import { RunsPage } from "./pages/Runs";
import { SuitesPage } from "./pages/Suites";
import { SettingsPage } from "./pages/Settings";
import { AccessPage } from "./pages/Access";
import { AboutPage } from "./pages/About";
import { AuditLogPage } from "./pages/AuditLog";
import { AiPanel, SparkIcon } from "./components/AiPanel";
import { toggleAi, useAi } from "./ai";
import "./styles.css";
import {
  Activity,
  CalendarClock,
  Info as InfoIcon,
  ListChecks,
  LogOut,
  MonitorSmartphone,
  Monitor,
  Moon,
  ScrollText,
  Server,
  Settings as SettingsIcon,
  Sun,
  Users,
  type LucideIcon,
} from "lucide-react";
import { Button } from "@/components/ui/button";

type Theme = "system" | "light" | "dark";
const THEME_NAMES: Record<Theme, string> = { system: "Auto theme", light: "Light theme", dark: "Dark theme" };
const THEME_ICONS: Record<Theme, LucideIcon> = { system: Monitor, light: Sun, dark: Moon };
const ROLE_NAMES: Record<string, string> = { none: "No access", reader: "Reader", tester: "Tester", admin: "Admin" };

/** "Alice Test" -> "AT", "admin" -> "AD". */
function initials(name: string): string {
  const parts = name.trim().split(/\s+/);
  return (parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : name.slice(0, 2)).toUpperCase();
}

function Logo() {
  return (
    <div className="brand">
      <img className="brand-mark" src="/logo-96.png" alt="" width={30} height={30} />
      TokenRidge
    </div>
  );
}

const SSO_ERRORS: Record<string, string> = {
  unreachable:
    "Could not reach the SSO provider. Try again later, or ask an admin to check Settings -> SSO (OpenID Connect).",
  denied: "The SSO provider did not sign you in. Try again, or ask an admin.",
  name_taken: "Your SSO username is already used by a local account. Ask an admin to rename or delete that account.",
  failed: "SSO sign-in failed. Try again, or ask an admin to look at the app log.",
};

function ssoErrorText(code: string | null): string {
  if (code === null) return "";
  return SSO_ERRORS[code] ?? SSO_ERRORS.failed;
}

function LoginPage({ onLogin }: { onLogin: (user: User) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  // An SSO error comes back in the address as ?sso_error=<code>; only our own texts are shown.
  const [error, setError] = useState(() => ssoErrorText(new URLSearchParams(window.location.search).get("sso_error")));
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
        <Button className="justify-center" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </Button>
        {providers?.sso && (
          <>
            <div className="divider">
              <span>or</span>
            </div>
            <Button asChild variant="outline" className="justify-center text-foreground">
              <a href="/api/auth/sso/login">{providers.sso_label}</a>
            </Button>
          </>
        )}
      </form>
    </div>
  );
}

function App() {
  const [user, setUser] = useState<User | null>(null);
  const ai = useAi();
  const dialog = useDialog();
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
  // Signed out (or not yet in): forget every loaded list, so the next user never sees the last one's
  // (the shared lists are kept for a few seconds; signing out does not reload the page).
  useEffect(() => {
    if (!user) queryClient.clear();
  }, [user]);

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
  async function signOutEverywhere() {
    const yes = await dialog.confirm({
      title: "Sign out everywhere?",
      message:
        "Every other browser and device where you are signed in is signed out (for example a computer you forgot to sign out of). You stay signed in here.",
      confirmLabel: "Sign out everywhere",
    });
    if (!yes) return;
    await api("/auth/sign-out-everywhere", "POST").catch(() => setUser(null));
  }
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
          <Button variant="outline" onClick={logout}>
            Sign out
          </Button>
        </div>
      </div>
    );
  }
  const link = ({ isActive }: { isActive: boolean }) => "nav-link" + (isActive ? " active" : "");
  const ThemeIcon = THEME_ICONS[theme];

  return (
    <div className={"shell" + (ai.open ? " ai-open" : "")}>
      {dialog.node}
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
          AI assistant
        </button>
        <hr className="nav-divider" />
        <div className="nav-group-label">Benchmarks</div>
        <NavLink to="/runs" className={link}>
          <Activity />
          Runs
        </NavLink>
        <NavLink to="/planned" className={link}>
          <CalendarClock />
          Planned
        </NavLink>
        <NavLink to="/suites" className={link}>
          <ListChecks />
          Test suites
        </NavLink>
        <NavLink to="/endpoints" className={link}>
          <Server />
          Endpoints
        </NavLink>
        {can(user, "admin") && (
          <>
            <div className="nav-group-label">Admin</div>
            <NavLink to="/access" className={link}>
              <Users />
              Access
            </NavLink>
            <NavLink to="/audit" className={link}>
              <ScrollText />
              Audit log
            </NavLink>
            <NavLink to="/settings" className={link}>
              <SettingsIcon />
              Settings
            </NavLink>
          </>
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
              <ThemeIcon />
              {THEME_NAMES[theme]}
            </button>
            <NavLink to="/about" className="foot-btn" title="Who made TokenRidge, version and licence">
              <InfoIcon />
              About
            </NavLink>
            <button className="foot-btn" onClick={logout} title="Sign out of TokenRidge">
              <LogOut />
              Sign out
            </button>
            <button
              className="foot-btn"
              onClick={signOutEverywhere}
              title="Sign out every other browser and device; you stay signed in here"
            >
              <MonitorSmartphone />
              Sign out everywhere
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
          {can(user, "admin") && <Route path="/audit" element={<AuditLogPage />} />}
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
// A saved or deleted prompt set or endpoint: the shared lists are read again where shown, later elsewhere.
window.addEventListener(SHARED_LISTS_CHANGED, () => queryClient.invalidateQueries({ queryKey: ["shared"] }));
createRoot(document.getElementById("root")!).render(
  <QueryClientProvider client={queryClient}>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </QueryClientProvider>,
);
