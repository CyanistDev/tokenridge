/** One line of a check result: ✓ or ✗, a bold label and the detail (also its hover text). */
export function CheckLine({ ok, label, detail }: { ok: boolean; label: string; detail: string }) {
  return (
    <div className="check-line" title={detail}>
      <span className={"check-mark " + (ok ? "good" : "bad")} aria-label={ok ? "passed" : "failed"}>
        {ok ? "✓" : "✗"}
      </span>
      <b>{label}</b> <span className="muted">{detail}</span>
    </div>
  );
}
