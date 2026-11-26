// Settings -> SSO sign-in: OpenID Connect settings. Environment variables win over this page.
import { FormEvent, useState } from "react";
import { api } from "../api";
import { CopyButton, ErrorBox, Field, Info, useLoad } from "../components";

export type SsoSettings = {
  enabled: boolean;
  issuer: string;
  client_id: string;
  has_client_secret: boolean;
  scopes: string;
  username_claim: string;
  groups_claim: string;
  sync_groups: boolean;
  button_label: string;
  public_url: string;
  locked: string[];
  redirect_uri: string;
  post_logout_uri: string;
};

// ------------------------------------------------------------------ SSO settings

export function SsoCard({ settings, onSaved }: { settings: SsoSettings; onSaved: (message: string) => void }) {
  const [form, setForm] = useState({ ...settings, client_secret: "" });
  const [error, setError] = useState("");
  const [test, setTest] = useState<{ ok: boolean; error?: string; issuer?: string; url: string } | null>(null);
  const isLocked = (key: string) => settings.locked.includes(key);
  const set = (key: string, value: unknown) => setForm({ ...form, [key]: value });
  const lockNote = (key: string) => (isLocked(key) ? "Set by an environment variable; change it there." : undefined);

  const text = (key: keyof SsoSettings, label: string, info: string, placeholder = "") => (
    <Field label={label} info={info} hint={lockNote(key)}>
      <input
        value={form[key] as string}
        onChange={(e) => set(key, e.target.value)}
        disabled={isLocked(key)}
        placeholder={placeholder}
      />
    </Field>
  );

  async function save(event: FormEvent) {
    event.preventDefault();
    setError("");
    const body: Record<string, unknown> = {};
    for (const key of [
      "enabled",
      "issuer",
      "client_id",
      "client_secret",
      "scopes",
      "username_claim",
      "groups_claim",
      "sync_groups",
      "button_label",
      "public_url",
    ]) {
      if (!isLocked(key)) body[key] = form[key as keyof typeof form];
    }
    try {
      await api("/settings/sso", "PUT", body);
      onSaved("SSO settings saved.");
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function runTest() {
    setTest(null);
    try {
      setTest(await api("/settings/sso/test", "POST"));
    } catch (e) {
      setTest({ ok: false, error: (e as Error).message, url: "" });
    }
  }

  return (
    <form className="card stack" onSubmit={save}>
      <ErrorBox error={error} />
      {settings.locked.length > 0 && (
        <div className="muted small">
          {settings.locked.length} setting{settings.locked.length === 1 ? " comes" : "s come"} from environment
          variables.
          <Info text="Environment variables (OIDC_ISSUER, OIDC_CLIENT_ID, ...) always win over this page. Those fields are greyed out here." />
        </div>
      )}
      <div className="form-grid">
        <label className="check full">
          <input
            type="checkbox"
            checked={form.enabled}
            disabled={isLocked("enabled")}
            onChange={(e) => set("enabled", e.target.checked)}
          />
          Offer SSO sign-in on the login page{" "}
          <span className="muted small">
            (local accounts always keep working){isLocked("enabled") && " · set by an environment variable"}
          </span>
        </label>
        {text(
          "issuer",
          "Issuer URL",
          "Address of your identity provider for this app:\nKeycloak: https://host/realms/<realm>\nMicrosoft Entra ID: https://login.microsoftonline.com/<tenant>/v2.0\nThe app reads <issuer>/.well-known/openid-configuration.",
          "https://login.example.com/realms/company",
        )}
        {text(
          "client_id",
          "Client ID",
          "The ID of the app registration (client) you created for TokenRidge at the provider.",
        )}
        <Field
          label="Client secret"
          info="Secret of the app registration. It is stored but never shown again; leave empty to keep the saved one."
          hint={
            lockNote("client_secret") ??
            (settings.has_client_secret ? "A secret is saved. Leave empty to keep it." : "No secret saved.")
          }
        >
          <input
            type="password"
            value={form.client_secret}
            onChange={(e) => set("client_secret", e.target.value)}
            disabled={isLocked("client_secret")}
            autoComplete="new-password"
          />
        </Field>
        {text("button_label", "Button text", "Text of the SSO button on the login page.")}
        {text(
          "scopes",
          "Scopes",
          "What the app asks the provider for. 'openid profile email' is enough for most providers; some need an extra scope such as 'groups' to send group names.",
        )}
        {text(
          "username_claim",
          "Username claim",
          "Which value of the provider's token becomes the username here. Usually preferred_username or email.",
        )}
        {text(
          "groups_claim",
          "Groups claim",
          "Name of the token value that lists the user's groups, usually 'groups'. A dotted path such as realm_access.roles also works.",
        )}
        {text(
          "public_url",
          "Public address of this app",
          "The address people open TokenRidge at, e.g. https://tokenridge.example.com.\nBehind a reverse proxy: needed, so the provider sends users back to the right place.\nEmpty: taken from the browser's request.",
          "https://tokenridge.example.com",
        )}
        <label className="check full">
          <input
            type="checkbox"
            checked={form.sync_groups}
            disabled={isLocked("sync_groups")}
            onChange={(e) => set("sync_groups", e.target.checked)}
          />
          Sync groups from SSO at every sign-in
          <Info
            text={
              "On: at every SSO sign-in the user is put in exactly the app groups linked to their SSO groups, and removed from every other group.\nOff: SSO users keep the groups an admin gives them by hand."
            }
          />
          {isLocked("sync_groups") && <span className="muted small"> · set by an environment variable</span>}
        </label>
      </div>
      <div className="small">
        Redirect URI to register at the provider:
        <Info text="Register this exact address as a redirect (callback) URI in the client settings at your provider." />{" "}
        <span className="mono">{settings.redirect_uri}</span>
      </div>
      <div className="small">
        Post-logout redirect URI:
        <Info
          text={
            "Sign out also signs SSO users out at the provider, which then sends them back to this address (the login page).\nRegister it at the provider as a post-logout (sign-out) redirect URI. Without it, some providers show an error after signing out."
          }
        />{" "}
        <span className="mono">{settings.post_logout_uri}</span>
      </div>
      {test &&
        (test.ok ? (
          <div className="alert info">
            Provider found: <span className="mono">{test.issuer}</span>
          </div>
        ) : (
          <div className="alert">
            Could not read {test.url || "the provider"}: {test.error}
          </div>
        ))}
      <div className="row justify-end">
        <button type="button" onClick={runTest}>
          Test connection
        </button>
        <button className="primary">Save SSO settings</button>
      </div>
    </form>
  );
}

/** The whole tab: explanation, saved message and the form. */
export function SsoTab() {
  const settings = useLoad(() => api<SsoSettings>("/settings/sso"), []);
  const [message, setMessage] = useState("");
  return (
    <section>
      <div className="muted small mb-10">
        Optional sign-in through your company's identity provider (OpenID Connect): Keycloak, Microsoft Entra ID, Okta,
        Google, Authentik and others. Local accounts always keep working. Who may do what is set with groups on the
        Access page.
      </div>
      <ErrorBox error={settings.error} />
      {message && <div className="alert info mb-10">{message}</div>}
      {settings.data && (
        <SsoCard
          key={JSON.stringify(settings.data)}
          settings={settings.data}
          onSaved={(text) => {
            setMessage(text);
            settings.reload();
          }}
        />
      )}
    </section>
  );
}
