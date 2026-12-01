// Status badge and error box.
import { statusLabel } from "../format";

/** Dot + word in the status colour (shadcn/ui badge look; colours per status in legacy.css `.badge.<status>`). */
export function StatusBadge({ status }: { status: string }) {
  return <span className={"badge " + status}>{statusLabel(status)}</span>;
}

export function ErrorBox({ error }: { error: string }) {
  return error ? (
    <div className="alert" role="alert">
      {error}
    </div>
  ) : null;
}
