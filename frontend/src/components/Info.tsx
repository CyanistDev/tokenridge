// The ⓘ icon with its floating tip, and HelpText (lines as bullets).
import { ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { computePosition, flip, offset, shift } from "@floating-ui/dom";

/** Small "i" icon. Hovering or focusing it shows a plain-words explanation. */
/**
 * The tip floats above the page (position: fixed, placed next to the icon when it opens), so it
 * never changes the size of the table or card it sits in, and is never cut off by them.
 */
/** ⓘ with a floating tip. `text` is the plain version (also read by screen readers); `content`
 *  can replace it with sections (bold headings, lines between). `wide` makes the panel wider
 *  instead of longer, for long explanations. `warn` shows a yellow "!" for a warning instead. */
export function Info({
  text,
  content,
  wide,
  warn,
}: {
  text: string;
  content?: ReactNode;
  wide?: boolean;
  warn?: boolean;
}) {
  return (
    <HoverTip text={text} content={content} wide={wide} className={"info-icon" + (warn ? " warn" : "")} role="note">
      {warn ? "!" : "i"}
    </HoverTip>
  );
}

/** The same floating tip as Info, shown when hovering or focusing `children` (for example a
 *  disabled button that says why it is off). Use it instead of the browser's `title` text. */
export function HoverTip({
  text,
  content,
  wide,
  className,
  role,
  children,
}: {
  text: string;
  content?: ReactNode;
  wide?: boolean;
  className?: string;
  role?: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const icon = useRef<HTMLSpanElement>(null);
  const tip = useRef<HTMLSpanElement>(null);
  // A floating tip would stay behind when the page scrolls: close it instead.
  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    document.addEventListener("scroll", close, true);
    return () => document.removeEventListener("scroll", close, true);
  }, [open]);
  // Place the tip with floating-ui (the usual library; react-select uses it too): below the icon,
  // flipped above when there is no room, always kept inside the window. Hidden until placed.
  useLayoutEffect(() => {
    if (!open || !icon.current || !tip.current) return;
    const floating = tip.current;
    computePosition(icon.current, floating, {
      strategy: "fixed",
      placement: "bottom-start",
      middleware: [offset(8), flip({ padding: 8 }), shift({ padding: 8 })],
    }).then(({ x, y }) => Object.assign(floating.style, { left: `${x}px`, top: `${y}px`, visibility: "visible" }));
  }, [open]);
  return (
    <span
      ref={icon}
      className={className}
      tabIndex={0}
      role={role}
      aria-label={text}
      onClick={role === "note" ? (e) => e.preventDefault() : undefined}
      onMouseEnter={() => setOpen(true)}
      onFocus={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onBlur={() => setOpen(false)}
    >
      {children}
      {open && (
        <span
          ref={tip}
          className={"info-tip rich" + (wide ? " wide" : "")}
          aria-hidden="true"
          style={{ top: 0, left: 0, visibility: "hidden" }}
        >
          {content ?? <HelpText text={text} />}
        </span>
      )}
    </span>
  );
}

/** A label at the start of a help line, e.g. "On:", "Chat completions:", "1. Models:" (short,
 *  no full stop inside), shown in bold. */
const HELP_LABEL = /^((?:\d+\.\s*)?[^.:]{1,45}:)\s+(.*)$/s;

function HelpLine({ line }: { line: string }) {
  const m = line.match(HELP_LABEL);
  return m ? (
    <>
      <b>{m[1]}</b> {m[2]}
    </>
  ) : (
    <>{line}</>
  );
}

/** Help text: one line = one point. Text with line breaks becomes a
 *  bullet list, each line's leading "Label:" in bold. A first line without a label (when the
 *  others have one, or when it ends with ":") stays a sentence above the list. A one-line text
 *  stays as written, with a leading "Label:" in bold too. */
export function HelpText({ text }: { text: string }) {
  const lines = text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length < 2) return <HelpLine line={text} />; // one line: as written, a leading "Label:" bold
  const first = lines[0];
  const labelled = (l: string) => HELP_LABEL.test(l);
  const intro = !labelled(first) && (first.endsWith(":") || lines.slice(1).some(labelled)) ? first : null;
  const items = intro ? lines.slice(1) : lines;
  return (
    <>
      {intro && <span>{intro}</span>}
      <ul className="tip-list">
        {items.map((l, i) => (
          <li key={i}>
            <HelpLine line={l} />
          </li>
        ))}
      </ul>
    </>
  );
}
