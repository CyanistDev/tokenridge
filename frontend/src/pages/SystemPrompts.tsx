// Test suites -> System prompts tab: named system prompts that suites choose under "1. Prompts to send".
// Built-in ones are locked like built-in prompt sets: they can be viewed and cloned, not edited.
import { FormEvent, useEffect, useState } from "react";
import { api, can } from "../api";
import { NAME_MAX, TEXT_MAX, PROMPT_MAX } from "../constants";
import { SystemPrompt, SystemPromptDraft, User } from "../types";
import {
  CharCount,
  Column,
  DataTable,
  ErrorBox,
  Field,
  HoverTip,
  Info,
  MassDelete,
  Modal,
  RevisionsButton,
  useDialog,
  useAction,
  useLoad,
} from "../components";
import { Button } from "@/components/ui/button";
import { libraryInfoColumns, libraryLeadColumns, SizeLine } from "./PromptSets";

export const SYSTEM_PROMPT_INFO =
  "Sent as the system message before every prompt, without the random tag, so the model server can cache it. Used for chat requests only.";

function usedByText(usedBy: { name: string }[]): string {
  if (usedBy.length <= 5) return usedBy.map((u) => u.name).join(", ");
  const first = usedBy
    .slice(0, 3)
    .map((u) => u.name)
    .join(", ");
  return `${usedBy.length} suites (${first} and ${usedBy.length - 3} more)`;
}

function SystemPromptForm({
  systemPrompt,
  draft,
  onClose,
  onSaved,
  onClone,
}: {
  systemPrompt: SystemPrompt | null;
  /** A new system prompt's starting values (Clone). */
  draft?: SystemPromptDraft;
  onClose: () => void;
  onSaved: () => void;
  /** Testers and up: Clone on a revision, with the address of its draft. */
  onClone?: (draftPath: string) => void;
}) {
  const locked = !!systemPrompt?.locked;
  const [name, setName] = useState(draft?.name ?? systemPrompt?.name ?? "");
  const [description, setDescription] = useState(draft?.description ?? systemPrompt?.description ?? "");
  const [text, setText] = useState(draft?.text ?? "");
  const [loaded, setLoaded] = useState(!systemPrompt); // an existing one's text comes from the server
  const [loadError, setLoadError] = useState("");
  const action = useAction();

  useEffect(() => {
    if (!systemPrompt) return;
    api<SystemPrompt>(`/system-prompts/${systemPrompt.id}`)
      .then((full) => {
        setText(full.text ?? "");
        setLoaded(true);
      })
      .catch((e) => setLoadError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- load once per prompt; a refreshed list must not overwrite unsaved edits
  }, [systemPrompt?.id]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const path = systemPrompt ? `/system-prompts/${systemPrompt.id}` : "/system-prompts";
    const ok = await action.run(() => api(path, systemPrompt ? "PUT" : "POST", { name, description, text }));
    if (ok) onSaved();
  }

  return (
    <Modal
      title={locked ? "Built-in system prompt" : systemPrompt ? "Edit system prompt" : "New system prompt"}
      onClose={onClose}
      wide
      actions={
        systemPrompt && (
          <RevisionsButton path={`/system-prompts/${systemPrompt.id}`} title={systemPrompt.name} onClone={onClone} />
        )
      }
    >
      <form className="stack" onSubmit={submit}>
        <ErrorBox error={loadError || action.error} />
        {locked && (
          <div className="alert info">
            A built-in system prompt from <b>{systemPrompt!.source}</b>. It cannot be changed; use <b>Clone</b> on the
            list to get a copy you can edit.
          </div>
        )}
        {!locked && systemPrompt && systemPrompt.used_by.length > 0 && (
          <div className="alert info">
            Used by {usedByText(systemPrompt.used_by)}. A change applies to their next runs; past runs keep the system
            prompt they used.
          </div>
        )}
        <div className="form-grid">
          <Field
            label="Name"
            hint={
              <>
                Short, to find it in the suite window. <CharCount value={name} max={NAME_MAX} />
              </>
            }
          >
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={NAME_MAX}
              required
              autoFocus={!locked}
              readOnly={locked}
            />
          </Field>
          <Field
            label="Description"
            hint={
              <>
                Optional. <CharCount value={description} max={TEXT_MAX} />
              </>
            }
          >
            <input
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              readOnly={locked}
              maxLength={TEXT_MAX}
            />
          </Field>
        </div>
        <div className="row justify-between flex-wrap gap-8">
          <span className="field-label m-0">
            <b>System prompt</b>
            <Info text={SYSTEM_PROMPT_INFO} />
          </span>
          {loaded && <SizeLine characters={text.length} />}
        </div>
        {loaded ? (
          <textarea
            className="prompt-text"
            value={text}
            rows={8}
            maxLength={PROMPT_MAX}
            readOnly={locked}
            required
            aria-label="System prompt"
            onChange={(e) => setText(e.target.value)}
          />
        ) : (
          <div className="muted">Loading…</div>
        )}
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            {locked ? "Close" : "Cancel"}
          </Button>
          {!locked && <Button disabled={!loaded}>Save</Button>}
        </div>
      </form>
    </Modal>
  );
}

export function SystemPromptsTab({ user }: { user: User }) {
  const { data, error, reload, setError } = useLoad(() => api<SystemPrompt[]>("/system-prompts"), []);
  const [editing, setEditing] = useState<SystemPrompt | null | "new">(null);
  const [draft, setDraft] = useState<SystemPromptDraft | undefined>(); // a clone, for the "new" window
  const dialog = useDialog();
  const canEdit = can(user, "tester");
  const [ticked, setTicked] = useState<Set<string | number>>(new Set()); // rows ticked for Delete selected

  async function remove(systemPrompt: SystemPrompt) {
    const yes = await dialog.confirm({
      title: `Delete system prompt "${systemPrompt.name}"?`,
      message: "Past runs keep their copy of the system prompt.",
      confirmLabel: "Delete",
      danger: true,
    });
    if (!yes) return;
    try {
      await api(`/system-prompts/${systemPrompt.id}`, "DELETE");
      reload();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  /** Clone (a system prompt or one of its revisions): the New window filled in; saved only by its Save. */
  async function cloneFrom(draftPath: string) {
    try {
      setDraft(await api<SystemPromptDraft>(draftPath));
      setEditing("new");
    } catch (e) {
      setError((e as Error).message);
    }
  }
  function closeForm() {
    setEditing(null);
    setDraft(undefined);
  }

  const columns: Column<SystemPrompt>[] = [
    ...libraryLeadColumns<SystemPrompt>(),
    ...libraryInfoColumns<SystemPrompt>("Text"),
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      stop: true,
      render: (s) => (
        <div className="row justify-end">
          {(s.locked || canEdit) && (
            <Button variant="outline" onClick={() => setEditing(s)}>
              {s.locked ? "View" : "Edit"}
            </Button>
          )}
          {canEdit && (
            <Button
              variant="outline"
              onClick={() => cloneFrom(`/system-prompts/${s.id}/clone`)}
              title="Opens a new system prompt with this text; nothing is saved until you press Save"
            >
              Clone
            </Button>
          )}
          {can(user, "admin") &&
            !s.locked &&
            (s.used_by.length > 0 ? (
              <HoverTip text="Used by a suite: choose another system prompt there first" className="inline-flex">
                <Button variant="danger" disabled>
                  Delete
                </Button>
              </HoverTip>
            ) : (
              <Button variant="danger" onClick={() => remove(s)}>
                Delete
              </Button>
            ))}
        </div>
      ),
    },
  ];

  return (
    <>
      {dialog.node}
      <div className="row justify-between mb-10">
        <div className="muted small">
          A system prompt goes before every prompt of a suite, untagged, so the model server can cache it. Choose one in
          any suite under <b>Prompts to send → System prompt</b>. Built-in ones (🔒): view or clone them.
        </div>
        <div className="row">
          {can(user, "admin") && (data?.length ?? 0) > 0 && (
            <MassDelete
              what="system prompt"
              items={(data ?? [])
                .filter((x) => ticked.has(x.id))
                .map((x) => ({ id: x.id, label: `#${x.id}-${x.name}` }))}
              remove={(id) => api(`/system-prompts/${id}`, "DELETE")}
              onDone={() => {
                setTicked(new Set());
                reload();
              }}
            />
          )}
          {canEdit && <Button onClick={() => setEditing("new")}>New system prompt</Button>}
        </div>
      </div>
      <ErrorBox error={error} />
      <div className="card flush">
        {data && (
          <DataTable
            rows={data}
            columns={columns}
            rowKey={(s) => s.id}
            defaultSort={{ key: "id", desc: true }}
            storageKey="system-prompts"
            empty="No system prompts yet."
            selection={
              can(user, "admin")
                ? { selected: ticked, onChange: setTicked, canSelect: (s) => !s.locked && s.used_by.length === 0 }
                : undefined
            }
          />
        )}
      </div>
      {editing && (
        <SystemPromptForm
          key={editing === "new" ? "new" : editing.id}
          systemPrompt={editing === "new" ? null : editing}
          draft={editing === "new" ? draft : undefined}
          onClose={closeForm}
          onSaved={() => {
            closeForm();
            reload();
          }}
          onClone={canEdit ? cloneFrom : undefined}
        />
      )}
    </>
  );
}
