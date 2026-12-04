// prompts.jsonl preview with its Download (Show command, Reproduce).
import { useEffect, useState } from "react";
import { Info } from "./Info";
import { SearchSelect } from "./SearchSelect";
import { Button } from "@/components/ui/button";

/**
 * prompts.jsonl in Show command and "Reproduce without the app": a short preview to read, and a
 * Download of one level and repetition. No Copy button, so nobody copies a huge text: the file
 * comes as a download, with real tags and the random order made when the button is clicked
 * (never saved). The same settings and choice always give the same file.
 */
export function PromptFileBlock({
  preview,
  levels,
  repetitions,
  initialLevel,
  onDownload,
  levelLabel = "Level",
  level: fixedLevel,
  repetition: fixedRepetition,
  onRepetition,
  pictures = false,
}: {
  preview: string;
  levels: number[];
  repetitions: number;
  initialLevel?: number;
  /** "Level", or "Unique prompts" for KV cache filling. */
  levelLabel?: string;
  onDownload: (level: number, repetition: number) => Promise<void>;
  /** Show command: the level chosen at the top of the window, so this block has no level picker of
   *  its own; its preview shows that stage's real tags and order. */
  level?: number;
  /** Show command: the Repetition ID is kept by the window (it loads that stage's preview). */
  repetition?: number;
  onRepetition?: (repetition: number) => void;
  /** The prompts have pictures: Download gives a .zip with the prompt files and the pictures. */
  pictures?: boolean;
}) {
  const [ownLevel, setLevel] = useState(initialLevel ?? levels[0] ?? 1);
  const level = fixedLevel ?? ownLevel;
  const [ownRepetition, setRepetition] = useState(1);
  const repetition = fixedRepetition ?? ownRepetition;
  const [error, setError] = useState("");
  useEffect(() => {
    if (initialLevel) setLevel(initialLevel);
  }, [initialLevel]);
  const download = () => {
    setError("");
    onDownload(level, repetition).catch((e) => setError(String(e.message ?? e)));
  };
  const realPreview = fixedLevel !== undefined;
  return (
    <div>
      <div className="row small prompt-file-head">
        <b>prompts.jsonl</b>
        <span className="row prompt-file-pick">
          {!realPreview && (
            <label className="row">
              {levelLabel}
              <SearchSelect
                compact
                ariaLabel={`${levelLabel} to download`}
                value={level}
                onChange={(v: number) => setLevel(v)}
                options={levels.map((c) => ({ value: c, label: String(c) }))}
              />
            </label>
          )}
          <label className="row">
            Repetition ID
            <SearchSelect
              compact
              ariaLabel="Repetition ID to download"
              value={repetition}
              onChange={(v: number) => {
                setRepetition(v);
                onRepetition?.(v);
              }}
              options={Array.from({ length: Math.max(1, repetitions) }, (_, i) => i + 1).map((r) => ({
                value: r,
                label: String(r),
              }))}
            />
          </label>
          <Button variant="link" type="button" onClick={download}>
            {pictures ? "Download .zip" : "Download"}
          </Button>
          <Info
            text={
              realPreview
                ? "Preview: the first lines of this level and repetition.\nDownload: the whole file."
                : "Preview: the first lines in list order.\nDownload: the whole file of one level and repetition."
            }
            content={<PromptFileHelp realPreview={realPreview} pictures={pictures} />}
          />
        </span>
      </div>
      {error && <div className="error-text small">{error}</div>}
      <pre className="code">{preview}</pre>
    </div>
  );
}

/** Help of PromptFileBlock: one bullet per point, the name in bold. realPreview = Show command. */
function PromptFileHelp({ realPreview, pictures }: { realPreview: boolean; pictures: boolean }) {
  return (
    <ul className="tip-list">
      <li>
        <b>Preview:</b>{" "}
        {realPreview
          ? "the first lines of the chosen level and repetition, with their real tags and order"
          : "the first lines in list order, [xxxxxx] in place of the tags (a run's tags are not saved)"}
        ; long lines cut. To read only; there is no Copy for this file.
      </li>
      <li>
        <b>Download:</b> the whole file for the chosen level and repetition, with real random tags and the random order
        when those switches are on. Made when you click, never saved.
      </li>
      {pictures && (
        <li>
          <b>Pictures:</b> the download is a .zip with prompts.jsonl, the pictures folder and, for GuideLLM,
          pictures-2.jsonl and up for prompts with more than one picture. With Avoid prefix-cache hits on, the pictures
          are the one-pixel copies this level and repetition sends. Unzip it where you run the command (its first
          lines).
        </li>
      )}
      <li>
        <b>Same file each time:</b> the same settings, level and repetition always give the same file.
      </li>
    </ul>
  );
}
