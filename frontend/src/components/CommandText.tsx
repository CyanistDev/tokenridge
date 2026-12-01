// Copying text, and commands shown as code with YOUR_API_KEY in red.
import { Fragment, useState } from "react";
import { Button } from "@/components/ui/button";

/** Copy text. The clipboard API only works over HTTPS or on localhost, so an older
 *  method (a hidden text box + the browser's copy command) is tried as well. */
async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const box = document.createElement("textarea");
    box.value = text;
    box.style.position = "fixed";
    box.style.opacity = "0";
    document.body.appendChild(box);
    box.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    box.remove();
    return ok;
  }
}

/** Button that copies text and says "Copied" for a moment (or that copying was blocked). */
export function CopyButton({
  text,
  label = "Copy",
  variant = "outline",
}: {
  text: string;
  label?: string;
  variant?: "outline" | "link" | "default";
}) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const copy = async () => {
    setState((await copyText(text)) ? "copied" : "failed");
    setTimeout(() => setState("idle"), 2500);
  };
  const shown = state === "copied" ? "Copied ✓" : state === "failed" ? "Copy blocked: select the text" : label;
  return (
    <Button type="button" variant={variant} size={variant === "outline" ? "sm" : "default"} onClick={copy}>
      {shown}
    </Button>
  );
}

/** Text the user must replace before running a shown command (the app never shows real API keys). */
export const API_KEY_PLACEHOLDER = "YOUR_API_KEY";

/** A command or file shown as code, with every YOUR_API_KEY in red so it is not missed.
 *  Only the look changes: copying still gives the plain text. */
export function CommandText({ text }: { text: string }) {
  const parts = text.split(API_KEY_PLACEHOLDER);
  return (
    <pre className="code">
      {parts.map((part, i) => (
        <Fragment key={i}>
          {part}
          {i < parts.length - 1 && (
            <span className="key-placeholder" title="Put your API key here">
              {API_KEY_PLACEHOLDER}
            </span>
          )}
        </Fragment>
      ))}
    </pre>
  );
}
