// Run page: the kubectl / helm / curl and bash tasks of this run (before and after it), with what each did.
import { useState } from "react";
import { Info } from "../components";
import { TaskIcon } from "../components/TaskList";
import { Run, ToolTask, ToolTaskResult } from "../types";
import { Button } from "@/components/ui/button";

const STATUS_BADGE: Record<ToolTaskResult["status"], { label: string; className: string }> = {
  ok: { label: "done", className: "completed" },
  failed: { label: "failed", className: "failed" },
  stopped: { label: "stopped at its time limit", className: "failed" },
};

function TaskLine({ task, result }: { task: ToolTask; result: ToolTaskResult | undefined }) {
  const [open, setOpen] = useState(false);
  const [scriptOpen, setScriptOpen] = useState(false);
  const badge = result ? STATUS_BADGE[result.status] : null;
  const isScript = task.tool === "bash" && !task.hidden;
  return (
    <div className="run-task">
      <div className="run-task-line">
        <TaskIcon kind="tool" />
        {task.name && task.name !== task.tool && <b>{task.name}</b>}
        {task.hidden ? (
          <span className="small">
            <code className="mono">{task.tool}</code> <span className="muted">command hidden</span>{" "}
            <Info text="Readers see which tasks ran and how they went. The command, its YAML or values and its output are shown to testers and admins." />
          </span>
        ) : isScript ? (
          <span className="small">
            <code className="mono">bash</code>{" "}
            <Button variant="outline" size="sm" type="button" onClick={() => setScriptOpen(!scriptOpen)}>
              {scriptOpen ? "Hide script" : "Show script"}
            </Button>
          </span>
        ) : (
          <code className="mono small run-task-command">
            {task.tool} {task.line}
          </code>
        )}
        {badge ? (
          <span className={`badge ${badge.className}`}>{badge.label}</span>
        ) : (
          <span className="muted small">not run</span>
        )}
        {result && (
          <span className="muted small">
            {result.exit_code !== null ? `exit code ${result.exit_code} · ` : ""}
            {result.seconds.toFixed(1)} s
          </span>
        )}
        {result?.output && (
          <Button variant="outline" size="sm" type="button" onClick={() => setOpen(!open)} aria-expanded={open}>
            {open ? "Hide output" : "Show output"}
          </Button>
        )}
      </div>
      {isScript && scriptOpen && <pre className="code">{task.line}</pre>}
      {result?.error && <div className="small run-task-error">{result.error}</div>}
      {open && result?.output && <pre className="code">{result.output}</pre>}
    </div>
  );
}

export function RunTasks({ run }: { run: Run }) {
  const before = run.tasks_before ?? [];
  const after = run.tasks_after ?? [];
  if (!before.length && !after.length) return null;
  const resultOf = (when: "before" | "after", index: number) =>
    (run.task_results ?? []).find((r) => r.when === when && r.index === index);
  return (
    <section className="card stack-tight">
      <h3 className="m-0">Tasks of this run</h3>
      {before.length > 0 && <div className="muted small">Before the run</div>}
      {before.map((task, index) => (
        <TaskLine key={`b${index}`} task={task} result={resultOf("before", index)} />
      ))}
      {after.length > 0 && <div className="muted small">After the run</div>}
      {after.map((task, index) => (
        <TaskLine key={`a${index}`} task={task} result={resultOf("after", index)} />
      ))}
    </section>
  );
}
