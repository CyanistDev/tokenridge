// Form building blocks: Field, CharCount, NumberInput.
import { ReactNode, useEffect, useState, InputHTMLAttributes } from "react";
import { Info } from "./Info";

export function Field({
  label,
  hint,
  info,
  full,
  className,
  children,
}: {
  label: ReactNode;
  hint?: ReactNode;
  info?: string;
  full?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <label className={"field" + (full ? " full" : "") + (className ? " " + className : "")}>
      <span className="field-label">
        {label}
        {info && <Info text={info} />}
      </span>
      {children}
      {hint && (typeof hint === "string" ? <span className="hint">{hint}</span> : hint)}
    </label>
  );
}

/** Live length of a capped text box, "12/30", red when the cap is reached. The box itself keeps
 * maxLength, so typing stops and pasted text is cut to the first characters. */
export function CharCount({ value, max }: { value: string; max: number }) {
  return (
    <span className={"hint char-count" + (value.length >= max ? " at-max" : "")} aria-live="polite">
      {value.length}/{max}
    </span>
  );
}

/**
 * Number box that may be empty while typing. A plain number input whose value is
 * Number(text) jumps to 0 the moment it is emptied; this one keeps the text, reports a number
 * only when the text is one, and puts the last valid number back when the box is left empty.
 */
export function NumberInput({
  value,
  onChange,
  ...rest
}: { value: number; onChange: (value: number) => void } & Omit<
  InputHTMLAttributes<HTMLInputElement>,
  "value" | "onChange" | "type"
>) {
  const [text, setText] = useState(String(value));
  // A new value from outside (loaded, saved, reset) replaces the text unless it already shows it.
  useEffect(() => {
    if (text.trim() === "" || Number(text) !== value) setText(String(value));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only a new value from outside; with text the box would refill while it is being typed in
  }, [value]);
  return (
    <input
      type="number"
      {...rest}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        if (e.target.value.trim() !== "" && !Number.isNaN(Number(e.target.value))) onChange(Number(e.target.value));
      }}
      onBlur={(e) => {
        if (text.trim() === "") setText(String(value));
        rest.onBlur?.(e);
      }}
    />
  );
}
