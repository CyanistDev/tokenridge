// Dialog windows: Modal (shadcn/ui Dialog), and useDialog for in-app questions and confirmations.
import { ReactNode, useState } from "react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { XIcon } from "lucide-react";
import { Field, CharCount } from "./FormFields";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/**
 * Dialog window. `actions` are shown at the top right, next to the title.
 * Not modal on purpose: the AI assistant panel next to it stays usable, and menus of pickers inside
 * it are not treated as "outside". Escape does not close it, so a half-filled form is never lost.
 */
export function Modal({
  title,
  onClose,
  actions,
  wide,
  children,
}: {
  title: string;
  onClose: () => void;
  actions?: ReactNode;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <DialogPrimitive.Root open modal={false}>
      <div className="overlay bg-black/50" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
        <DialogPrimitive.Content
          className={cn(
            "modal relative rounded-xl border bg-card text-card-foreground shadow-lg outline-none",
            wide && "wide",
          )}
          aria-describedby={undefined}
          onInteractOutside={(e) => e.preventDefault()}
          onEscapeKeyDown={(e) => e.preventDefault()}
        >
          <div className="modal-head pr-8">
            <DialogPrimitive.Title className="m-0 text-xl font-semibold tracking-tight">{title}</DialogPrimitive.Title>
            {actions && <div className="row">{actions}</div>}
          </div>
          <button type="button" onClick={onClose} className="modal-close" aria-label="Close" title="Close">
            <XIcon className="size-4" />
          </button>
          {children}
        </DialogPrimitive.Content>
      </div>
    </DialogPrimitive.Root>
  );
}

// ---------------------------------------------------------------- dialogs
// In-app replacements for the browser's prompt() and confirm() boxes.

type DialogRequest = {
  title: string;
  message?: string;
  confirmLabel?: string;
  danger?: boolean;
  // When "input" is set the dialog asks for a text value.
  input?: { label: string; initial?: string; type?: "text" | "password"; minLength?: number; maxLength?: number };
  resolve: (value: string | null) => void;
};

/**
 * const dialog = useDialog();
 *   const name = await dialog.ask({ title: "Rename run", input: { label: "Name", initial: run.name } });  // string or null
 *   const yes  = await dialog.confirm({ title: "Delete run?", message: "...", danger: true });            // true or false
 * Put {dialog.node} somewhere in the page's JSX.
 */
export function useDialog() {
  const [request, setRequest] = useState<DialogRequest | null>(null);
  const [value, setValue] = useState("");

  function open(options: Omit<DialogRequest, "resolve">): Promise<string | null> {
    setValue(options.input?.initial ?? "");
    return new Promise((resolve) => setRequest({ ...options, resolve }));
  }
  function close(result: string | null) {
    request?.resolve(result);
    setRequest(null);
  }

  const node = request && (
    <Modal title={request.title} onClose={() => close(null)}>
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault();
          close(request.input ? value : "yes");
        }}
      >
        {request.message && <div>{request.message}</div>}
        {request.input && (
          <Field
            label={request.input.label}
            hint={
              request.input.maxLength && request.input.type !== "password" ? (
                <CharCount value={value} max={request.input.maxLength} />
              ) : undefined
            }
          >
            <input
              type={request.input.type ?? "text"}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              minLength={request.input.minLength}
              maxLength={request.input.maxLength}
              autoFocus
              required={!!request.input.minLength}
              autoComplete={request.input.type === "password" ? "new-password" : "off"}
            />
          </Field>
        )}
        <div className="modal-foot mt-4">
          <Button variant="outline" type="button" onClick={() => close(null)}>
            Cancel
          </Button>
          <Button variant={request.danger ? "destructive" : "default"} autoFocus={!request.input}>
            {request.confirmLabel ?? "Save"}
          </Button>
        </div>
      </form>
    </Modal>
  );

  return {
    node,
    ask: open,
    confirm: (options: Omit<DialogRequest, "resolve" | "input">) => open(options).then((result) => result !== null),
  };
}
