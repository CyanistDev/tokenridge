// Dialog windows: Modal, and useDialog for in-app questions and confirmations.
import { ReactNode, useState } from "react";
import { Field, CharCount } from "./FormFields";

/** Dialog window. `actions` are shown at the top right, next to the title. */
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
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={"modal" + (wide ? " wide" : "")} role="dialog" aria-label={title}>
        <div className="modal-head">
          <h1 style={{ margin: 0, fontSize: 18 }}>{title}</h1>
          {actions && <div className="row">{actions}</div>}
        </div>
        {children}
      </div>
    </div>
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
          <button type="button" onClick={() => close(null)}>
            Cancel
          </button>
          <button className={request.danger ? "primary danger-fill" : "primary"} autoFocus={!request.input}>
            {request.confirmLabel ?? "Save"}
          </button>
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
