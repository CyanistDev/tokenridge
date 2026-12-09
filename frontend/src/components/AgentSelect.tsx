// The agent picker of New run and of the endpoint checks.
import { useEffect } from "react";
import { api } from "../api";
import { AGENT_STATUS_LABEL } from "../texts";
import { AgentName } from "../types";
import { SearchSelect } from "./SearchSelect";
import { useLoad } from "./useLoad";

const STATUS_HINT: Record<AgentName["status"], string> = {
  online: "Online",
  busy: "Busy: tests wait their turn",
  offline: "Offline: tests wait until it is back",
  off: "Turned off: cannot be picked",
  needs_token: "Needs a sign-up token: tests wait until it has one",
};

/** Agents that start a test right away (busy ones queue it, which is normal). */
const READY: AgentName["status"][] = ["online", "busy"];

/** Shown where an agent's TokenRidge version is not the app's (Settings → Agents, every agent picker). */
export function AgentVersionWarning({ appVersion, agentVersion }: { appVersion: string; agentVersion: string | null }) {
  return (
    <span className="hint warn-text small">
      ⚠ Agent version mismatch! App version: {appVersion}, Agent version: {agentVersion}
    </span>
  );
}

/** Agents that can take work: every one except those turned off. */
export function usableAgents(agents: AgentName[] | null): AgentName[] {
  return (agents ?? []).filter((a) => a.status !== "off");
}

/**
 * Pick one agent. With only one usable agent it is picked for you. Offline agents can be picked
 * (the test waits for them); turned-off agents are shown but cannot be picked.
 */
export function AgentSelect({
  value,
  onChange,
  ariaLabel,
  compact,
  required = true,
}: {
  value: number | null;
  onChange(id: number | null): void;
  ariaLabel: string;
  compact?: boolean;
  /** Off where the agent is only for a helper (Find metrics), so the form saves without one. */
  required?: boolean;
}) {
  const agents = useLoad(() => api<AgentName[]>("/agents/names"), []);
  const usable = usableAgents(agents.data);
  const only = usable.length === 1 ? usable[0].id : null;
  useEffect(() => {
    if (value === null && only !== null) onChange(only);
  }, [value, only, onChange]);
  const options = (agents.data ?? []).map((a) => ({
    value: a.id,
    label: a.name,
    detail: STATUS_HINT[a.status] ?? AGENT_STATUS_LABEL[a.status],
    disabled: a.status === "off",
    muted: !READY.includes(a.status),
  }));
  const chosen = (agents.data ?? []).find((a) => a.id === value);
  const warning = chosen && !READY.includes(chosen.status) ? STATUS_HINT[chosen.status] : "";
  const versionDiffers = !!chosen?.agent_version_differs;
  const picker = (
    <SearchSelect
      options={options}
      value={value}
      onChange={(v) => onChange(v === null ? null : Number(v))}
      ariaLabel={ariaLabel}
      placeholder={
        agents.data && !usable.length ? "No agent yet: an admin adds one in Settings → Agents" : "Pick an agent…"
      }
      noOptions="No agents: an admin adds one in Settings → Agents"
      compact={compact}
      required={required}
    />
  );
  if (!warning && !versionDiffers) return picker;
  // Small warnings above the picker: the chosen agent is not online (tests wait), or its version is not the app's.
  return (
    <div className={compact ? "inline-flex items-center gap-2 flex-wrap" : "stack-tight"}>
      {warning && (
        <span className="hint warn-text small">
          ⚠ {chosen?.name}: {warning}
        </span>
      )}
      {versionDiffers && <AgentVersionWarning appVersion={chosen.app_version} agentVersion={chosen.agent_version} />}
      {picker}
    </div>
  );
}
