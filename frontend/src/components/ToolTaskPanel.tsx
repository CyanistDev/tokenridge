// The ⚙ panel of a kubectl, helm, curl or bash task in the New run task list: name, command line (bash:
// a script), kubeconfig (kubectl, helm; optional for bash), values (helm), time limit, skip certificate
// check (curl), on failure. The app checks the command line when the window is saved and shows the
// reason if it is refused.
import { LABEL_MAX } from "../constants";
import { BASH_WARNING, TOOL_TASK_TEXT } from "../texts";
import { ToolName } from "../types";
import { CharCount, NumberInput } from "./FormFields";
import { Info } from "./Info";
import { SearchSelect } from "./SearchSelect";

/** The task's own name in small text above its Name field, so a renamed task still says what it is. */
export function TaskNameNote({ name }: { name: string }) {
  return <div className="entry-panel-full muted small entry-original">Task name: {name}</div>;
}

/** A kubectl task whose command is apply: it sends the YAML pasted with it. */
export const isKubectlApply = (row: { kind: string; line?: string }) =>
  row.kind === "kubectl" && (row.line ?? "").trim().split(/\s+/).includes("apply");

const HELM_VALUES_EXAMPLE = "maxNumSeqs: 64\ngpuMemoryUtilization: 0.85";
const MANIFEST_EXAMPLE =
  'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: vllm-settings\n  namespace: llm\ndata:\n  MAX_NUM_SEQS: "64"';

export const TOOL_LINE_MAX = 2000;
export const SCRIPT_MAX = 100_000;
const NO_KUBECONFIG = 0;
const BASH_EXAMPLE =
  'set -e\nkubectl -n llm rollout restart deployment/vllm\nkubectl -n llm rollout status deployment/vllm --timeout=10m\necho "vLLM restarted"';

/** What a bash task can do, in full: on Settings -> Tasks (the task's ⚙ panel has one short line). */
export function BashWarning() {
  return (
    <div className="alert warn compact" role="note">
      <b>Bash tasks run any script on the agent</b>
      <ul className="tip-list">
        {BASH_WARNING.map((point) => (
          <li key={point}>{point}</li>
        ))}
      </ul>
    </div>
  );
}

/** The parts of a task row this panel edits. */
export type ToolRowFields = {
  key: number;
  kind: ToolName;
  name: string;
  line?: string;
  kubeconfigId?: number | null;
  values?: string;
  minutes?: number;
  skipCert?: boolean;
  continueOnFailure?: boolean;
};

export const TOOL_PLACEHOLDER: Record<ToolName, string> = {
  kubectl: "rollout restart deployment/vllm -n llm",
  helm: "upgrade vllm vllm --repo https://charts.example.com/ -n llm --reuse-values --set maxNumSeqs=64",
  curl: "-X POST https://vllm.example.com/reset_prefix_cache",
  bash: BASH_EXAMPLE,
};

type PartProps = { row: ToolRowFields; change: (fields: Partial<ToolRowFields>) => void };

/** kubectl, helm, curl: one line after the tool's name. */
function CommandLine({ row, change }: PartProps) {
  return (
    <>
      <label className="small" htmlFor={`tool-line-${row.key}`}>
        Command{" "}
        <Info
          text={row.kind === "kubectl" ? `${TOOL_TASK_TEXT.applyNote}\n${TOOL_TASK_TEXT.line}` : TOOL_TASK_TEXT.line}
        />
      </label>
      <div className="stack-tight">
        <div className="tool-line">
          <span className="mono muted">{row.kind}</span>
          <input
            id={`tool-line-${row.key}`}
            className="mono"
            value={row.line ?? ""}
            onChange={(e) => change({ line: e.target.value })}
            placeholder={TOOL_PLACEHOLDER[row.kind]}
            maxLength={TOOL_LINE_MAX}
          />
        </div>
        <CharCount value={row.line ?? ""} max={TOOL_LINE_MAX} />
      </div>
    </>
  );
}

/** bash: a script of many lines. */
function ScriptBox({ row, change }: PartProps) {
  return (
    <>
      <label className="small" htmlFor={`tool-line-${row.key}`}>
        Script <Info text={TOOL_TASK_TEXT.script} />
      </label>
      <div className="stack-tight">
        <textarea
          id={`tool-line-${row.key}`}
          className="mono"
          rows={10}
          spellCheck={false}
          value={row.line ?? ""}
          onChange={(e) => change({ line: e.target.value })}
          placeholder={TOOL_PLACEHOLDER.bash}
          maxLength={SCRIPT_MAX}
        />
        <CharCount value={row.line ?? ""} max={SCRIPT_MAX} />
      </div>
    </>
  );
}

export function ToolTaskPanel({
  row,
  change,
  kubeconfigs,
  longest,
  defaultMinutes,
}: {
  row: ToolRowFields;
  change: (fields: Partial<ToolRowFields>) => void;
  kubeconfigs: { id: number; name: string }[];
  longest: number; // the longest custom task time; 0 = no limit
  defaultMinutes: number; // for tasks without their own time (Settings -> Tasks)
}) {
  const cap = longest || 100000;
  const isBash = row.kind === "bash";
  const usesCluster = row.kind !== "curl";
  const kubeconfigOptions = [
    ...(isBash ? [{ value: NO_KUBECONFIG, label: "No kubeconfig" }] : []),
    ...kubeconfigs.map((k) => ({ value: k.id, label: k.name })),
  ];
  return (
    <div className="entry-panel">
      {isBash && (
        <div className="entry-panel-full hint warn-text caution" role="note">
          ⚠ It's dangerous and can break the agent or have unintended consequences. Use it with care!
        </div>
      )}
      <TaskNameNote name={row.kind} />
      <label className="small" htmlFor={`tool-name-${row.key}`}>
        Name <span className="muted">(optional)</span>
      </label>
      <div className="stack-tight">
        <input
          id={`tool-name-${row.key}`}
          value={row.name}
          onChange={(e) => change({ name: e.target.value })}
          placeholder="e.g. Restart vLLM"
          maxLength={LABEL_MAX}
        />
        <CharCount value={row.name} max={LABEL_MAX} />
      </div>
      {isBash ? <ScriptBox row={row} change={change} /> : <CommandLine row={row} change={change} />}
      {usesCluster && (
        <>
          <span className="small">
            Kubeconfig <Info text={isBash ? TOOL_TASK_TEXT.bashKubeconfig : TOOL_TASK_TEXT.kubeconfig} />
          </span>
          {kubeconfigs.length ? (
            <SearchSelect
              ariaLabel="Kubeconfig"
              value={row.kubeconfigId ?? (isBash ? NO_KUBECONFIG : null)}
              onChange={(id: number) => change({ kubeconfigId: id === NO_KUBECONFIG ? null : id })}
              placeholder="Pick a kubeconfig…"
              options={kubeconfigOptions}
            />
          ) : (
            <span className="hint warn-text">
              {isBash ? "None yet (optional)" : "No kubeconfigs yet"}: an admin adds them in Settings → Kubeconfigs.
            </span>
          )}
        </>
      )}
      {(row.kind === "helm" || isKubectlApply(row)) && (
        <>
          <label className="small" htmlFor={`tool-values-${row.key}`}>
            {row.kind === "helm" ? "Values (YAML)" : "YAML to apply"}{" "}
            <Info text={row.kind === "helm" ? TOOL_TASK_TEXT.values : TOOL_TASK_TEXT.manifest} />
          </label>
          <textarea
            id={`tool-values-${row.key}`}
            className="mono"
            rows={row.kind === "helm" ? 4 : 8}
            value={row.values ?? ""}
            onChange={(e) => change({ values: e.target.value })}
            placeholder={row.kind === "helm" ? HELM_VALUES_EXAMPLE : MANIFEST_EXAMPLE}
            required={row.kind === "kubectl"}
          />
        </>
      )}
      <label className="small" htmlFor={`tool-minutes-${row.key}`}>
        Time limit (minutes) <Info text={TOOL_TASK_TEXT.minutes} />
      </label>
      <NumberInput
        id={`tool-minutes-${row.key}`}
        min={1}
        max={cap}
        value={row.minutes ?? Math.min(defaultMinutes, cap)}
        onChange={(v) => change({ minutes: Math.min(Math.max(1, v), cap) })}
      />
      {row.kind === "curl" && (
        <>
          <span className="small">Certificate</span>
          <div className="stack-tight">
            <label className="check small">
              <input
                type="checkbox"
                checked={!!row.skipCert}
                onChange={(e) => change({ skipCert: e.target.checked })}
              />
              Allow -k (skip the certificate check) <Info text={TOOL_TASK_TEXT.skipCert} />
            </label>
            {row.skipCert && (
              <span className="hint warn-text">Insecure: the request could be read or changed on the way.</span>
            )}
          </div>
        </>
      )}
      <span className="small">On failure</span>
      <label className="check small">
        <input
          type="checkbox"
          checked={!!row.continueOnFailure}
          onChange={(e) => change({ continueOnFailure: e.target.checked })}
        />
        Continue on failure
      </label>
    </div>
  );
}
