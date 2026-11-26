// "Start at" + "Repeat" of a planned test (New run window and the Edit window on Planned tests).
// Repeating tests run by a cron expression in UTC. The presets make it from the chosen start
// time; "Custom" lets you type one. All times shown to you are in your browser's time zone.
import { useEffect, useState } from "react";
import { api } from "../api";
import { fmtDate } from "../format";
import { Field } from "./FormFields";
import { SearchSelect } from "./SearchSelect";

export type Repeat = "once" | "hourly" | "daily" | "weekly" | "custom";
export const REPEAT_LABELS: Record<Repeat, string> = {
  once: "Once",
  hourly: "Every hour",
  daily: "Every day",
  weekly: "Every week",
  custom: "Custom (cron)",
};
const TIME_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone;
/** The browser's time zone as "<abbreviation> (<offset>)", e.g. "EST (GMT-5)". Zones without an
 * abbreviation (the browser only knows "GMT+3") use their city: "Istanbul (GMT+3)". */
function zoneLabel(): string {
  const part = (style: "short" | "shortOffset") =>
    new Intl.DateTimeFormat("en-US", { timeZoneName: style })
      .formatToParts(new Date())
      .find((p) => p.type === "timeZoneName")?.value ?? "";
  const offset = part("shortOffset") || "GMT";
  const short = part("short");
  const name = short && !short.startsWith("GMT") ? short : TIME_ZONE.split("/").pop()!.replace(/_/g, " ");
  return `${name} (${offset})`;
}
const TIME_ZONE_LABEL = zoneLabel();
/** A next-run time in the browser's time zone, without seconds: "11/22/2026, 6:00 PM". */
const runTime = (iso: string) => fmtDate(iso, "short");

/** Value for a datetime-local input: local time, one hour from now, rounded to 5 minutes. */
export function defaultStartTime(): string {
  const time = new Date(Date.now() + 60 * 60 * 1000);
  time.setMinutes(Math.ceil(time.getMinutes() / 5) * 5, 0, 0);
  return toLocalInput(time);
}

/** A moment as the text of a datetime-local input (local time, minutes). */
export function toLocalInput(time: Date): string {
  return new Date(time.getTime() - time.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

/** Cron (UTC) of a preset, from the local start time: the same rule as the server (preset_cron). */
function presetCron(repeat: Repeat, startAt: string): string {
  const at = new Date(startAt);
  if (Number.isNaN(at.getTime())) return "";
  if (repeat === "hourly") return `${at.getUTCMinutes()} * * * *`;
  if (repeat === "daily") return `${at.getUTCMinutes()} ${at.getUTCHours()} * * *`;
  if (repeat === "weekly") return `${at.getUTCMinutes()} ${at.getUTCHours()} * * ${at.getUTCDay()}`;
  return "";
}

export function RepeatPicker({
  startAt,
  onStartAt,
  repeat,
  onRepeat,
  cron,
  onCron,
}: {
  startAt: string;
  onStartAt: (value: string) => void;
  repeat: Repeat;
  onRepeat: (value: Repeat) => void;
  cron: string;
  onCron: (value: string) => void;
}) {
  const [preview, setPreview] = useState<{ valid: boolean; error?: string; next: string[] } | null>(null);
  // A preset writes its expression into the box whenever the start time or the choice changes.
  const shown = repeat === "custom" ? cron : presetCron(repeat, startAt);

  // Next 3 starts of the expression, asked from the server (it runs the same cron library).
  useEffect(() => {
    if (repeat === "once" || !shown.trim()) {
      setPreview(null);
      return;
    }
    const timer = window.setTimeout(() => {
      const after = Number.isNaN(new Date(startAt).getTime()) ? undefined : new Date(startAt).toISOString();
      api<{ valid: boolean; error?: string; next: string[] }>("/schedules/cron-preview", "POST", { cron: shown, after })
        .then(setPreview)
        .catch(() => setPreview(null));
    }, 300);
    return () => window.clearTimeout(timer);
  }, [repeat, shown, startAt]);

  return (
    <>
      <Field
        label={repeat === "once" ? "Start at" : "First start"}
        hint={`Your time (${TIME_ZONE}).`}
        info={
          "The test waits on the Planned page and starts by itself at this time.\nThe app must be running then.\nIf another test is still running, it waits in the queue.\nA repeating test starts at the first time of its schedule from here on."
        }
      >
        <input type="datetime-local" value={startAt} onChange={(e) => onStartAt(e.target.value)} required />
      </Field>
      <Field
        label="Repeat"
        info={
          "Once: a single test.\nEvery hour, day or week: a cron expression made from the start time (shown below).\nCustom: type your own cron expression.\nRuns of a repeating test keep the test's name; the Date created column tells them apart."
        }
      >
        <SearchSelect
          ariaLabel="Repeat"
          value={repeat}
          onChange={(next: Repeat) => {
            if (next === "custom" && !cron) onCron(shown || presetCron("daily", startAt)); // start from what was shown
            onRepeat(next);
          }}
          options={(Object.keys(REPEAT_LABELS) as Repeat[]).map((key) => ({ value: key, label: REPEAT_LABELS[key] }))}
        />
      </Field>
      {repeat !== "once" && (
        <Field
          label={
            <>
              Cron expression (<b>UTC</b>)
            </>
          }
          full
          info={
            "Cron runs in UTC on the server, so it stays the same wherever people open the app.\nThe next runs below are shown in your own time."
          }
        >
          <input
            className="mono"
            value={shown}
            readOnly={repeat !== "custom"}
            onChange={(e) => onCron(e.target.value)}
            placeholder="30 6 * * 1-5"
            required
            aria-label="Cron expression"
          />
          {repeat !== "custom" && <span className="hint">Made from the start time; choose Custom to change it.</span>}
          {/* Next runs right under the expression, in the browser's time zone. */}
          {preview &&
            (preview.valid ? (
              <div className="cron-next">
                <span className="hint">Next runs, {TIME_ZONE_LABEL}:</span>
                {preview.next.map((t) => (
                  <span key={t} className="cron-next-box">
                    {runTime(t)}
                  </span>
                ))}
              </div>
            ) : (
              <span className="hint error-text">{preview.error}</span>
            ))}
        </Field>
      )}
      {repeat !== "once" && (
        // Cron usage: a section of its own under the field.
        <div className="cron-usage full">
          <div className="cron-usage-title">Cron usage</div>
          <table className="cron-table">
            <tbody>
              <tr className="mono">
                <td>*</td>
                <td>*</td>
                <td>*</td>
                <td>*</td>
                <td>*</td>
              </tr>
              <tr>
                <td>minute (0 - 59)</td>
                <td>hour (0 - 23)</td>
                <td>day of the month (1 - 31)</td>
                <td>month (1 - 12)</td>
                <td>day of the week (0 - 6)</td>
              </tr>
            </tbody>
          </table>
          <ul className="cron-chars">
            <li>
              <span className="mono">*</span> — Any value (wildcard).
            </li>
            <li>
              <span className="mono">,</span> — List of values (e.g., <span className="mono">1,3,5</span> for Monday,
              Wednesday, Friday).
            </li>
            <li>
              <span className="mono">-</span> — Range of values (e.g., <span className="mono">9-17</span> for 9 AM
              through 5 PM).
            </li>
            <li>
              <span className="mono">/</span> — Step/increment values (e.g., <span className="mono">*/5</span> for every
              5 units).
            </li>
          </ul>
        </div>
      )}
    </>
  );
}
