// Test suites -> Prompt sets tab: named lists of prompts that suites use. Built-in sets (MT-Bench,
// HumanEval) are locked: they can be viewed and cloned, not edited.
import {
  DragEvent,
  FormEvent,
  ReactNode,
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Trash2 } from "lucide-react";
import { Link } from "react-router";
import { api, can } from "../api";
import { NAME_MAX, PICTURE_MAX_MB, PICTURE_TYPES, PICTURES_PER_PROMPT, PROMPT_MAX, TEXT_MAX } from "../constants";
import { approxTokens, fmt, fmtDate } from "../format";
import { Picture, PromptSet, PromptSetDraft, User } from "../types";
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
  idColumn,
} from "../components";
import {
  AddPicturesButton,
  draggingFiles,
  pictureFiles,
  PromptPictures,
  PromptSetKindIcon,
  setKindText,
  uploadPictures,
  usePictureDrop,
} from "../components/PromptPictures";
import { Button } from "@/components/ui/button";

/** "12,345 characters · approx 3,087 tokens". */
export function SizeLine({ characters, prefix = "" }: { characters: number; prefix?: string }) {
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

const TEXT_FILE_TYPES = ".txt,.md,.json,.jsonl,.csv,.xml,.html,.py,.log";

/** Help of Upload files: what each kind of file adds, one bullet each. */
function UploadHelp() {
  return (
    <ul className="tip-list">
      <li>
        <b>Text files</b> ({TEXT_FILE_TYPES.split(",").join(", ")}): each file is one prompt, as written.
      </li>
      <li>
        <b>.jsonl files:</b> one prompt per line. A line can be a JSON text, or an object with "prompt", "text",
        "question" or "turns" (the first turn is used); any other line is taken as written.
      </li>
      <li>
        <b>Pictures</b> (JPEG, PNG or WebP, up to {PICTURE_MAX_MB} MB each): each picture becomes a new prompt with that
        picture; write the question about it in its box.
      </li>
      <li>
        <b>Drag and drop:</b> drop files anywhere in this window to add them the same way. Drop pictures on a prompt to
        add them to that prompt (up to {PICTURES_PER_PROMPT}).
      </li>
      <li>
        <b>Where they go:</b> new prompts are added at the end; a new set's first empty box is replaced. Empty boxes are
        left out when saving.
      </li>
    </ul>
  );
}

/** One prompt in the set window: a card with its number and size, the text, and its pictures. */
/** One prompt's box. Memoized: with thousands of prompts, a key press redraws only the box typed in. */
const PromptCard = memo(function PromptCard({
  index,
  text,
  pictureIds,
  pictureInfo,
  locked,
  removable,
  busy,
  onText,
  onRemove,
  onAddPictures,
  onRemovePicture,
}: {
  index: number;
  text: string;
  pictureIds: number[];
  pictureInfo: Record<number, Picture>;
  locked: boolean;
  removable: boolean;
  busy: boolean;
  onText: (index: number, text: string) => void;
  onRemove: (index: number) => void;
  onAddPictures: (index: number, files: File[]) => void;
  onRemovePicture: (index: number, place: number) => void;
}) {
  const addPictures = (files: File[]) => onAddPictures(index, files);
  const drop = usePictureDrop(addPictures, locked);
  const number = index + 1;
  return (
    <div className={"set-prompt" + (drop.over ? " drop-over" : "")} {...drop.handlers}>
      <textarea
        className="prompt-text"
        value={text}
        rows={2}
        maxLength={PROMPT_MAX}
        readOnly={locked}
        aria-label={`Prompt ${number}`}
        placeholder={
          locked ? undefined : pictureIds.length ? "Write the question about the picture" : `Prompt ${number}`
        }
        onChange={(e) => onText(index, e.target.value)}
      />
      {!locked && (
        <div className="set-prompt-tools">
          <AddPicturesButton count={pictureIds.length} number={number} busy={busy} onAdd={addPictures} />
          {removable && (
            <Button
              variant="ghost"
              size="icon-sm"
              type="button"
              className="prompt-tool danger"
              title="Remove this prompt"
              aria-label={`Remove prompt ${number}`}
              onClick={() => onRemove(index)}
            >
              <Trash2 />
            </Button>
          )}
        </div>
      )}
      <div className="set-prompt-foot">
        <span className="small">
          <b>Prompt {number}</b> <SizeLine characters={text.length} />
        </span>
        {drop.over && <span className="drop-note small">Drop to add to prompt {number}</span>}
        <PromptPictures
          ids={pictureIds}
          info={pictureInfo}
          number={number}
          readOnly={locked}
          onRemove={(place) => onRemovePicture(index, place)}
        />
      </div>
    </div>
  );
});

const NO_PICTURES: number[] = [];

/** A big set opens with its first prompts only (5,000 boxes took 1.6 s); the rest come with Show more. */
const PROMPTS_FIRST_SHOWN = 100;
const PROMPTS_MORE = 500;

/** Which prompt boxes are drawn: the first `shown`, and every prompt added in this window (from tailStart on),
 *  so a new or uploaded prompt is always visible. The hidden ones are still saved. */
const isDrawn = (index: number, shown: number, tailStart: number) => index < shown || index >= tailStart;

function HiddenPrompts({
  from,
  to,
  onMore,
  onAll,
}: {
  from: number;
  to: number;
  onMore: () => void;
  onAll: () => void;
}) {
  const count = to - from;
  return (
    <div className="hidden-prompts row gap-8 flex-wrap">
      <span className="muted">
        Prompts {fmt(from + 1, 0)}–{fmt(to, 0)} are not shown, to keep this window quick. They are kept and saved.
      </span>
      {count > PROMPTS_MORE && (
        <Button variant="outline" size="sm" type="button" onClick={onMore}>
          Show {fmt(PROMPTS_MORE, 0)} more
        </Button>
      )}
      <Button variant="outline" size="sm" type="button" onClick={onAll}>
        Show all {fmt(count, 0)}
      </Button>
    </div>
  );
}

function PromptSetForm({
  promptSet,
  draft,
  onClose,
  onSaved,
  onClone,
}: {
  promptSet: PromptSet | null;
  /** A new set's starting values (Clone). */
  draft?: PromptSetDraft;
  onClose: () => void;
  onSaved: () => void;
  /** Testers and up: Clone on a revision, with the address of its draft. */
  onClone?: (draftPath: string) => void;
}) {
  const locked = !!promptSet?.locked;
  const cloned = !promptSet && !!draft?.prompts.length;
  const [name, setName] = useState(draft?.name ?? promptSet?.name ?? "");
  const [description, setDescription] = useState(draft?.description ?? promptSet?.description ?? "");
  const [prompts, setPrompts] = useState<string[]>(promptSet ? [] : cloned ? draft.prompts : [""]);
  // Picture ids per prompt, kept in step with `prompts`; sizes of the pictures by id.
  const [pictures, setPictures] = useState<number[][]>(promptSet ? [] : cloned ? draft.prompt_images : [[]]);
  const [pictureInfo, setPictureInfo] = useState<Record<number, Picture>>({});
  const [uploadingTo, setUploadingTo] = useState<number | null>(null);
  const [importing, setImporting] = useState(false);
  const [dropOver, setDropOver] = useState(false); // files dragged over the window (not over a prompt)
  const [loaded, setLoaded] = useState(!promptSet); // an existing set's prompts come from the server
  const [shown, setShown] = useState(PROMPTS_FIRST_SHOWN); // the first prompts drawn (see isDrawn)
  // Where the prompts added in this window start.
  const [tailStart, setTailStart] = useState(promptSet ? 0 : cloned ? draft.prompts.length : 1);
  const [problem, setProblem] = useState(""); // loading the set, or a file that cannot be added
  const action = useAction();
  const file = useRef<HTMLInputElement>(null);
  const total = prompts.reduce((sum, p) => sum + p.length, 0);
  const tooLong = prompts.some((p) => p.length > PROMPT_MAX);

  // 1. An existing set: load its prompts (lists only carry a preview). A clone has them: only its pictures' sizes.
  useEffect(() => {
    if (!promptSet) {
      const ids = [...new Set((draft?.prompt_images ?? []).flat())];
      if (ids.length)
        api<Picture[]>("/pictures/info", "POST", { ids })
          .then((found) => rememberPictures(found))
          .catch((e) => setProblem(e.message));
      return;
    }
    api<PromptSet>(`/prompt-sets/${promptSet.id}`)
      .then((full) => {
        const texts = full.prompts ?? [];
        const ids = texts.map((_, i) => full.prompt_images?.[i] ?? []);
        setPrompts(texts);
        setPictures(ids);
        setTailStart(texts.length);
        setLoaded(true);
        return ids.some((list) => list.length)
          ? api<Picture[]>("/pictures/info", "POST", { ids: [...new Set(ids.flat())] })
          : [];
      })
      .then((found) => rememberPictures(found))
      .catch((e) => setProblem(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- load once per set; a refreshed list must not overwrite unsaved edits
  }, [promptSet?.id]);

  function rememberPictures(found: Picture[]) {
    if (found.length) setPictureInfo((known) => ({ ...known, ...Object.fromEntries(found.map((p) => [p.id, p])) }));
  }

  // 1b. Pictures: added to one prompt (button or drop), uploaded first, at most 4 per prompt.
  async function addPictures(index: number, files: File[]) {
    if (!files.length || uploadingTo !== null) return;
    if ((pictures[index]?.length ?? 0) + files.length > PICTURES_PER_PROMPT)
      return setProblem(`A prompt can have at most ${PICTURES_PER_PROMPT} pictures.`);
    setUploadingTo(index);
    try {
      const uploaded = await uploadPictures(files);
      rememberPictures(uploaded);
      setPictures((current) => current.map((ids, i) => (i === index ? [...ids, ...uploaded.map((p) => p.id)] : ids)));
      setProblem("");
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setUploadingTo(null);
    }
  }

  // The handlers the prompt boxes get stay the same from render to render, so a box redraws only when its
  // own values change.
  const setText = useCallback((index: number, text: string) => {
    setPrompts((current) => current.map((p, i) => (i === index ? text : p)));
  }, []);
  const removePicture = useCallback((index: number, place: number) => {
    setPictures((current) => current.map((ids, i) => (i === index ? ids.filter((_, p) => p !== place) : ids)));
  }, []);
  const removePrompt = useCallback((index: number) => {
    setPrompts((current) => current.filter((_, i) => i !== index));
    setPictures((current) => current.filter((_, i) => i !== index));
    setTailStart((start) => (index < start ? start - 1 : start)); // the added prompts move up one with the rest
  }, []);
  // addPictures reads the current pictures and upload state: the boxes call its latest version.
  const latestAddPictures = useRef(addPictures);
  useLayoutEffect(() => {
    latestAddPictures.current = addPictures;
  });
  const addPicturesTo = useCallback((index: number, files: File[]) => latestAddPictures.current(index, files), []);

  // 2. Files (Upload files or a drop on the window) add prompts at the end: one per text file, one per
  // line of a .jsonl file, and one per picture (with that picture, its text still to write).
  async function addFiles(fileList: FileList | null) {
    // Copy the list first: the file box is cleared right after this starts, which empties it.
    const files = Array.from(fileList ?? []);
    if (!files.length || importing) return;
    const pictureList = pictureFiles(fileList);
    const textFiles = files.filter((file) => !pictureList.includes(file) && !file.type.startsWith("image/"));
    if (pictureList.length + textFiles.length < files.length)
      return setProblem("Only text files and JPEG, PNG or WebP pictures can be added.");
    setImporting(true);
    try {
      const texts = await promptTexts(textFiles);
      const uploaded = await uploadPictures(pictureList);
      rememberPictures(uploaded);
      appendPrompts([...texts, ...uploaded.map(() => "")], [...texts.map(() => []), ...uploaded.map((p) => [p.id])]);
      if (!name.trim()) setName(files[0].name.replace(/\.[^.]+$/, "").slice(0, NAME_MAX));
      setProblem("");
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setImporting(false);
    }
  }

  async function promptTexts(files: File[]): Promise<string[]> {
    let added: string[] = [];
    for (const chosen of files) added = added.concat(await promptsFromFile(chosen));
    const tooBig = added.find((p) => p.length > PROMPT_MAX);
    if (tooBig)
      throw new Error(
        `A prompt in the file has ${fmt(tooBig.length, 0)} characters; one prompt can have at most ${fmt(PROMPT_MAX, 0)}.`,
      );
    return added;
  }

  // A new set's single empty box (without pictures) is replaced instead of kept.
  function appendPrompts(texts: string[], pictureIds: number[][]) {
    const replace = prompts.length === 1 && !prompts[0].trim() && !pictures[0]?.length;
    setPrompts(replace ? texts : [...prompts, ...texts]);
    setPictures(replace ? pictureIds : [...pictures, ...pictureIds]);
    if (replace) setTailStart(0);
  }

  // 2b. A drop anywhere in the window adds files like Upload files; it never lets the browser open the file
  // (which would leave the page). A drop on a prompt is handled by that prompt.
  const windowDrop = locked
    ? {}
    : {
        onDragOver: (event: DragEvent) => {
          if (!draggingFiles(event)) return;
          const overPrompt = event.defaultPrevented; // a prompt takes these pictures
          event.preventDefault();
          setDropOver(!overPrompt);
        },
        onDragLeave: (event: DragEvent) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropOver(false);
        },
        onDrop: (event: DragEvent) => {
          if (!draggingFiles(event)) return;
          event.preventDefault();
          setDropOver(false);
          addFiles(event.dataTransfer.files);
        },
      };

  async function submit(event: FormEvent) {
    event.preventDefault();
    setProblem("");
    const ok = await action.run(() =>
      api(promptSet ? `/prompt-sets/${promptSet.id}` : "/prompt-sets", promptSet ? "PUT" : "POST", {
        name,
        description,
        prompts,
        prompt_images: pictures,
      }),
    );
    if (ok) onSaved();
  }

  return (
    <Modal
      title={locked ? "Built-in prompt set" : promptSet ? "Edit prompt set" : "New prompt set"}
      onClose={onClose}
      wide
      actions={
        promptSet && <RevisionsButton path={`/prompt-sets/${promptSet.id}`} title={promptSet.name} onClone={onClone} />
      }
    >
      <form className={"stack" + (dropOver ? " window-drop-over" : "")} onSubmit={submit} {...windowDrop}>
        <ErrorBox error={problem || action.error} />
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
                "One request per prompt, sent exactly as written (a prompt may have several lines).\nSent in this order, then from the top again.\nPictures: up to 4 per prompt (JPEG, PNG or WebP, up to 10 MB each), sent with the prompt. Only vision models take them, and only Chat requests."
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
            prompts.map((prompt, index) =>
              !isDrawn(index, shown, tailStart) ? (
                index === shown && (
                  <HiddenPrompts
                    key="hidden"
                    from={shown}
                    to={tailStart}
                    onMore={() => setShown(shown + PROMPTS_MORE)}
                    onAll={() => setShown(prompts.length)}
                  />
                )
              ) : (
                <PromptCard
                  key={index}
                  index={index}
                  text={prompt}
                  pictureIds={pictures[index] ?? NO_PICTURES}
                  pictureInfo={pictureInfo}
                  locked={locked}
                  removable={prompts.length > 1}
                  busy={uploadingTo === index}
                  onText={setText}
                  onRemove={removePrompt}
                  onAddPictures={addPicturesTo}
                  onRemovePicture={removePicture}
                />
              ),
            )}
        </div>
        {!locked && loaded && (
          <div className="row gap-8 flex-wrap">
            <Button
              variant="outline"
              type="button"
              onClick={() => {
                setPrompts([...prompts, ""]);
                setPictures([...pictures, []]);
              }}
            >
              Add prompt
            </Button>
            <input
              ref={file}
              type="file"
              multiple
              accept={`${TEXT_FILE_TYPES},${PICTURE_TYPES}`}
              hidden
              aria-label="Prompt files"
              onChange={(e) => {
                addFiles(e.target.files);
                e.target.value = "";
              }}
            />
            <span className="row gap-4">
              <Button variant="outline" type="button" disabled={importing} onClick={() => file.current?.click()}>
                {importing ? "Adding files…" : "Upload files"}
              </Button>
              <Info
                text="Add many prompts at once from text files, .jsonl files or pictures."
                content={<UploadHelp />}
                wide
              />
            </span>
            <span className="muted small">
              {dropOver ? (
                <b className="drop-note">Drop to add the files as new prompts</b>
              ) : (
                "Or drop files and pictures anywhere in this window. Empty boxes are left out when saving."
              )}
            </span>
          </div>
        )}
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            {locked ? "Close" : "Cancel"}
          </Button>
          {!locked && <Button disabled={!loaded || tooLong}>Save</Button>}
        </div>
      </form>
    </Modal>
  );
}

/** Suites that use a set or system prompt: their ids as links ("#12"), wrapping; hovering one shows the
 * suite's name. A link opens that suite. */
/** What prompt sets and system prompts show alike in their lists. */
interface LibraryItem {
  id: number;
  name: string;
  description: string;
  locked: boolean;
  characters: number;
  preview: string;
  used_by: { id: number; name: string }[];
  created_by: string | null;
  created_at: string;
}

/** Name and Type: the first columns of the Prompt sets and System prompts lists. kind = an icon before
 * the name and its words for the search box (prompt sets: text only, or text and pictures). */
export function libraryLeadColumns<T extends LibraryItem>(kind?: {
  icon: (s: T) => ReactNode;
  text: (s: T) => string;
}): Column<T>[] {
  return [
    idColumn<T>(),
    {
      key: "name",
      label: "Name",
      value: (s) => s.name,
      filterText: (s) => `${s.name} #${s.id} ${s.description} ${kind?.text(s) ?? ""}`,
      wrap: true,
      render: (s) => (
        <>
          {kind?.icon(s)}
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
  ];
}

/** Size, the text preview, Used by suites, Created by and Date created. */
export function libraryInfoColumns<T extends LibraryItem>(previewLabel: string): Column<T>[] {
  return [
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
      label: previewLabel,
      value: (s) => s.preview,
      wrap: true,
      render: (s) => <div className="small prompt-preview">{s.preview}</div>,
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
    // Built-in items stay on top (newest first otherwise).
    {
      key: "created_at",
      label: "Date created",
      value: (s) => (s.locked ? "" : s.created_at),
      filterText: (s) => fmtDate(s.created_at),
      render: (s) => fmtDate(s.created_at),
    },
  ];
}

function UsedBy({ suites }: { suites: { id: number; name: string }[] }) {
  if (!suites.length) return <span className="muted">no suite</span>;
  return (
    <div className="used-by">
      {suites.map((u) => (
        <HoverTip key={u.id} text={u.name}>
          <Link to={`/suites?suite=${u.id}`} onClick={(e) => e.stopPropagation()}>
            #{u.id}
          </Link>
        </HoverTip>
      ))}
    </div>
  );
}

export function PromptSetsTab({
  user,
  openId = null,
  onOpened,
}: {
  user: User;
  /** A set to open as soon as the list is loaded (a link from the Test suites table); onOpened is called after. */
  openId?: number | null;
  onOpened?: () => void;
}) {
  const { data, error, reload, setError } = useLoad(() => api<PromptSet[]>("/prompt-sets"), [], 0, "prompt-sets");
  const [editing, setEditing] = useState<PromptSet | null | "new">(null);
  const [draft, setDraft] = useState<PromptSetDraft | undefined>(); // a clone, for the "new" window
  useEffect(() => {
    if (!openId || !data) return;
    const wanted = data.find((s) => s.id === openId);
    if (wanted) setEditing(wanted);
    onOpened?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per link; onOpened is new on every render
  }, [openId, data]);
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
    try {
      await api(`/prompt-sets/${promptSet.id}`, "DELETE");
      reload();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  /** Clone (a set or one of its revisions): the New prompt set window filled in; saved only by its Save. */
  async function cloneFrom(draftPath: string) {
    try {
      setDraft(await api<PromptSetDraft>(draftPath));
      setEditing("new");
    } catch (e) {
      setError((e as Error).message);
    }
  }
  function closeForm() {
    setEditing(null);
    setDraft(undefined);
  }

  const columns: Column<PromptSet>[] = [
    ...libraryLeadColumns<PromptSet>({
      icon: (s) => <PromptSetKindIcon pictures={s.pictures} />,
      text: (s) => setKindText(s.pictures),
    }),
    { key: "count", label: "Prompts", num: true, value: (s) => s.count },
    {
      key: "pictures",
      label: (
        <>
          Pictures
          <Info text="Pictures on the prompts, sent with them. A set with pictures needs a vision model and Chat requests." />
        </>
      ),
      num: true,
      value: (s) => s.pictures,
      render: (s) => (s.pictures ? fmt(s.pictures, 0) : <span className="muted">–</span>),
    },
    ...libraryInfoColumns<PromptSet>("First prompt"),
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
            <Button variant="outline" onClick={() => setEditing(s)}>
              View
            </Button>
          ) : (
            canEdit && (
              <Button variant="outline" onClick={() => setEditing(s)}>
                Edit
              </Button>
            )
          )}
          {canEdit && (
            <Button
              variant="outline"
              onClick={() => cloneFrom(`/prompt-sets/${s.id}/clone`)}
              title="Opens a new prompt set with these prompts; nothing is saved until you press Save"
            >
              Clone
            </Button>
          )}
          {can(user, "admin") &&
            !s.locked &&
            (s.used_by.length > 0 ? (
              <HoverTip text="Used by a suite: remove it there first" className="inline-flex">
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
          {canEdit && <Button onClick={() => setEditing("new")}>New prompt set</Button>}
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
