// Test suites -> Prompt sets tab: named lists of prompts that suites use. Built-in sets (MT-Bench,
// HumanEval) are locked: they can be viewed and cloned, not edited.
import { FormEvent, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, can } from "../api";
import { NAME_MAX, TEXT_MAX, PROMPT_MAX } from "../constants";
import { approxTokens, fmt, fmtDate } from "../format";
import { PromptSet, User } from "../types";
import {
  CharCount,
  Column,
  DataTable,
  ErrorBox,
  Field,
  Info,
  MassDelete,
  Modal,
  useDialog,
  useLoad,
} from "../components";

/** "12,345 characters · approx 3,087 tokens". */
function SizeLine({ characters, prefix = "" }: { characters: number; prefix?: string }) {
  return (
    <span className={"hint" + (characters > PROMPT_MAX && !prefix ? " error-text" : "")}>
      {prefix}
      {fmt(characters, 0)} characters · approx {fmt(approxTokens(characters), 0)} tokens
      {characters > PROMPT_MAX && !prefix && ` · more than the limit of ${fmt(PROMPT_MAX, 0)}`}
    </span>
  );
}

/**
 * Prompts from an uploaded file. A .jsonl file gives one prompt per line: a line that is a JSON
 * string, or an object with "prompt", "text", "question" or "turns" (first turn), else the line
 * itself. Any other file is one prompt (a long document, for example).
 */
async function promptsFromFile(file: File): Promise<string[]> {
  const content = await file.text();
  if (!file.name.toLowerCase().endsWith(".jsonl")) return [content];
  return content
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => {
      try {
        const item = JSON.parse(line);
        if (typeof item === "string") return item;
        const found = item?.prompt ?? item?.text ?? item?.question ?? item?.turns?.[0];
        return typeof found === "string" ? found : line;
      } catch {
        return line;
      }
    });
}

function PromptSetForm({
  promptSet,
  onClose,
  onSaved,
}: {
  promptSet: PromptSet | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const locked = !!promptSet?.locked;
  const [name, setName] = useState(promptSet?.name ?? "");
  const [description, setDescription] = useState(promptSet?.description ?? "");
  const [prompts, setPrompts] = useState<string[]>(promptSet ? [] : [""]);
  const [loaded, setLoaded] = useState(!promptSet); // an existing set's prompts come from the server
  const [error, setError] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const total = prompts.reduce((sum, p) => sum + p.length, 0);
  const tooLong = prompts.some((p) => p.length > PROMPT_MAX);

  // 1. An existing set: load its prompts (lists only carry a preview).
  useEffect(() => {
    if (!promptSet) return;
    api<PromptSet>(`/prompt-sets/${promptSet.id}`)
      .then((full) => {
        setPrompts(full.prompts ?? []);
        setLoaded(true);
      })
      .catch((e) => setError(e.message));
  }, [promptSet?.id]);

  // 2. Files add prompts at the end (one per file, or one per line of a .jsonl file).
  async function addFiles(fileList: FileList | null) {
    // Copy the list first: the file box is cleared right after this starts, which empties it.
    const files = Array.from(fileList ?? []);
    if (!files.length) return;
    let added: string[] = [];
    for (const chosen of files) added = added.concat(await promptsFromFile(chosen));
    const tooBig = added.find((p) => p.length > PROMPT_MAX);
    if (tooBig)
      return setError(
        `A prompt in the file has ${fmt(tooBig.length, 0)} characters; one prompt can have at most ${fmt(PROMPT_MAX, 0)}.`,
      );
    setError("");
    // A new set's single empty box is replaced instead of kept.
    setPrompts((current) => (current.length === 1 && !current[0].trim() ? added : [...current, ...added]));
    if (!name.trim()) setName(files[0].name.replace(/\.[^.]+$/, "").slice(0, 120));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    try {
      await api(promptSet ? `/prompt-sets/${promptSet.id}` : "/prompt-sets", promptSet ? "PUT" : "POST", {
        name,
        description,
        prompts,
      });
      onSaved();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <Modal
      title={locked ? "Built-in prompt set" : promptSet ? "Edit prompt set" : "New prompt set"}
      onClose={onClose}
      wide
    >
      <form className="stack" onSubmit={submit}>
        <ErrorBox error={error} />
        {locked && (
          <div className="alert info">
            A built-in set from <b>{promptSet!.source}</b>. It cannot be changed; use <b>Clone</b> on the list to get a
            copy you can edit.
          </div>
        )}
        {!locked && promptSet && promptSet.used_by.length > 0 && (
          <div className="alert info">
            Used by{" "}
            {promptSet.used_by.length > 5
              ? `${promptSet.used_by.length} suites (${promptSet.used_by
                  .slice(0, 3)
                  .map((u) => u.name)
                  .join(", ")} and ${promptSet.used_by.length - 3} more)`
              : promptSet.used_by.map((u) => u.name).join(", ")}
            . A change applies to their next runs; past runs keep the prompts they used.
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
            <b>Prompts</b>
            <Info
              text={
                "Each prompt is sent to the model as one request, exactly as written; a prompt may have many lines.\nThe suite sends them in this order and starts again at the top.\nOne prompt can have up to 1,000,000 characters (approx 250,000 tokens).\nTokens are an estimate (about 4 characters per token in English); the model's tokenizer decides the real number."
              }
            />
          </span>
          {loaded && (
            <SizeLine prefix={`${prompts.length} prompt${prompts.length === 1 ? "" : "s"} · `} characters={total} />
          )}
        </div>
        <div className="set-prompts">
          {!loaded && <div className="muted">Loading…</div>}
          {loaded &&
            prompts.map((prompt, index) => (
              <div key={index} className="set-prompt">
                <div className="row justify-between gap-8">
                  <span className="small">
                    <b>Prompt {index + 1}</b> <SizeLine characters={prompt.length} />
                  </span>
                  {!locked && prompts.length > 1 && (
                    <button
                      type="button"
                      className="danger"
                      onClick={() => setPrompts(prompts.filter((_, i) => i !== index))}
                      aria-label={`Remove prompt ${index + 1}`}
                    >
                      Remove
                    </button>
                  )}
                </div>
                <textarea
                  className="prompt-text"
                  value={prompt}
                  rows={4}
                  maxLength={PROMPT_MAX}
                  readOnly={locked}
                  aria-label={`Prompt ${index + 1}`}
                  onChange={(e) => setPrompts(prompts.map((p, i) => (i === index ? e.target.value : p)))}
                />
              </div>
            ))}
        </div>
        {!locked && loaded && (
          <div className="row gap-8 flex-wrap">
            <button type="button" onClick={() => setPrompts([...prompts, ""])}>
              Add prompt
            </button>
            <input
              ref={file}
              type="file"
              multiple
              accept=".txt,.md,.json,.jsonl,.csv,.xml,.html,.py,.log"
              hidden
              aria-label="Prompt files"
              onChange={(e) => {
                addFiles(e.target.files);
                e.target.value = "";
              }}
            />
            <button type="button" onClick={() => file.current?.click()}>
              Upload files
            </button>
            <span className="muted small">
              One prompt per file; a .jsonl file adds one prompt per line. Empty boxes are left out when saving.
            </span>
          </div>
        )}
        <div className="modal-foot">
          <button type="button" onClick={onClose}>
            {locked ? "Close" : "Cancel"}
          </button>
          {!locked && (
            <button className="primary" disabled={!loaded || tooLong}>
              Save
            </button>
          )}
        </div>
      </form>
    </Modal>
  );
}

/** Suites that use a set, one per line as "#id-name" links. More than 5: the list scrolls in a
 * box five lines high, so one busy set does not make its row very tall. */
function UsedBy({ suites }: { suites: { id: number; name: string }[] }) {
  if (!suites.length) return <span className="muted">no suite</span>;
  return (
    <div className={"used-by" + (suites.length > 5 ? " scrolls" : "")}>
      {suites.map((u) => (
        <Link key={u.id} to={`/suites?suite=${u.id}`} onClick={(e) => e.stopPropagation()}>
          #{u.id}-{u.name}
        </Link>
      ))}
    </div>
  );
}

export function PromptSetsTab({ user }: { user: User }) {
  const { data, error, reload, setError } = useLoad(() => api<PromptSet[]>("/prompt-sets"), []);
  const [editing, setEditing] = useState<PromptSet | null | "new">(null);
  const dialog = useDialog();
  const canEdit = can(user, "tester");
  const [ticked, setTicked] = useState<Set<string | number>>(new Set()); // rows ticked for Delete selected

  async function remove(promptSet: PromptSet) {
    const yes = await dialog.confirm({
      title: `Delete prompt set "${promptSet.name}"?`,
      message: "Past runs keep their copy of the prompts.",
      confirmLabel: "Delete",
      danger: true,
    });
    if (!yes) return;
    await api(`/prompt-sets/${promptSet.id}`, "DELETE").catch((e) => setError(e.message));
    reload();
  }
  async function clone(promptSet: PromptSet) {
    try {
      setEditing(await api<PromptSet>(`/prompt-sets/${promptSet.id}/clone`, "POST"));
      reload();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const columns: Column<PromptSet>[] = [
    {
      key: "name",
      label: "Name",
      value: (s) => s.name,
      filterText: (s) => `${s.name} #${s.id} ${s.description}`,
      wrap: true,
      render: (s) => (
        <>
          <b>{s.name}</b> <span className="muted small">#{s.id}</span>
          {s.description && (
            <div className="muted small clip-text" title={s.description.slice(0, 500)}>
              {s.description}
            </div>
          )}
        </>
      ),
    },
    {
      key: "source",
      label: "Type",
      value: (s) => (s.locked ? "Built-in" : "Custom"),
      render: (s) =>
        s.locked ? (
          <span className="badge" title="Built-in: view or clone, cannot be changed">
            🔒 Built-in
          </span>
        ) : (
          <span className="muted">Custom</span>
        ),
    },
    { key: "count", label: "Prompts", num: true, value: (s) => s.count },
    {
      key: "characters",
      label: "Size",
      num: true,
      value: (s) => s.characters,
      render: (s) => (
        <>
          {fmt(s.characters, 0)} chars
          <div className="muted small">approx {fmt(approxTokens(s.characters), 0)} tokens</div>
        </>
      ),
    },
    {
      key: "preview",
      label: "First prompt",
      value: (s) => s.preview,
      wrap: true,
      render: (s) => (
        <div
          className="small"
          style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 60, overflow: "hidden", maxWidth: 380 }}
        >
          {s.preview}
        </div>
      ),
    },
    // Suite ids as links (the name shows on hover); a link opens that suite.
    {
      key: "used_by",
      label: "Used by suites",
      value: (s) => s.used_by.map((u) => u.id).join(", ") || null,
      filterText: (s) => s.used_by.map((u) => `#${u.id} ${u.name}`).join(" "),
      className: "used-col",
      render: (s) => <UsedBy suites={s.used_by} />,
    },
    { key: "created_by", label: "Created by", value: (s) => s.created_by || null },
    // Built-in sets stay on top (newest first otherwise).
    {
      key: "created_at",
      label: "Date created",
      value: (s) => (s.locked ? "" : s.created_at),
      filterText: (s) => fmtDate(s.created_at),
      render: (s) => fmtDate(s.created_at),
    },
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      stop: true,
      render: (s) => (
        <div className="row justify-end">
          {s.locked ? (
            <button onClick={() => setEditing(s)}>View</button>
          ) : (
            canEdit && <button onClick={() => setEditing(s)}>Edit</button>
          )}
          {canEdit && (
            <button onClick={() => clone(s)} title="Make a copy you can edit">
              Clone
            </button>
          )}
          {can(user, "admin") && !s.locked && (
            <button
              className="danger"
              onClick={() => remove(s)}
              disabled={s.used_by.length > 0}
              title={s.used_by.length ? "Used by a suite: remove it there first" : undefined}
            >
              Delete
            </button>
          )}
        </div>
      ),
    },
  ];

  return (
    <>
      {dialog.node}
      <div className="row justify-between mb-10">
        <div className="muted small">
          A prompt set is a list of prompts. Tick sets in any suite under <b>Prompts to send → Prompt sets</b>. Built-in
          sets (🔒) come from open benchmarks: view or clone them.
        </div>
        <div className="row">
          {can(user, "admin") && (data?.length ?? 0) > 0 && (
            <MassDelete
              what="prompt set"
              items={(data ?? [])
                .filter((x) => ticked.has(x.id))
                .map((x) => ({ id: x.id, label: `#${x.id}-${x.name}` }))}
              remove={(id) => api(`/prompt-sets/${id}`, "DELETE")}
              onDone={() => {
                setTicked(new Set());
                reload();
              }}
            />
          )}
          {canEdit && (
            <button className="primary" onClick={() => setEditing("new")}>
              New prompt set
            </button>
          )}
        </div>
      </div>
      <ErrorBox error={error} />
      <div className="card flush">
        {data && (
          <DataTable
            rows={data}
            columns={columns}
            rowKey={(s) => s.id}
            defaultSort={{ key: "created_at", desc: true }}
            storageKey="prompt-sets"
            empty="No prompt sets yet."
            selection={
              can(user, "admin")
                ? { selected: ticked, onChange: setTicked, canSelect: (s) => !s.locked && s.used_by.length === 0 }
                : undefined
            }
          />
        )}
      </div>
      {editing && (
        <PromptSetForm
          key={editing === "new" ? "new" : editing.id}
          promptSet={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            reload();
          }}
        />
      )}
    </>
  );
}
