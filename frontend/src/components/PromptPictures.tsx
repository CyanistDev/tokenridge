// Pictures on one prompt (image prompt sets): small chips under the text, an Add icon button, and drop.
import { DragEvent, useRef, useState } from "react";
import { FileText, ImagePlus, Images, X } from "lucide-react";
import { uploadFile } from "../api";
import { Button } from "@/components/ui/button";
import { PICTURE_MAX_MB, PICTURE_TYPES, PICTURES_PER_PROMPT } from "../constants";
import { sizeText } from "../format";
import { Picture } from "../types";

/** What a prompt set holds, for its icon and its search words: text only, or text and pictures. */
export const setKindText = (pictures: number) => (pictures ? "Text and pictures" : "Text only");

/** Icon before a prompt set's name (list, set picker): a page for text only, pictures for text and pictures. */
export function PromptSetKindIcon({ pictures }: { pictures: number }) {
  const label = setKindText(pictures);
  const Icon = pictures ? Images : FileText;
  return (
    <span className={"set-kind-icon" + (pictures ? " pictures" : "")} title={label}>
      <Icon size={15} aria-label={label} role="img" />
    </span>
  );
}

/** The picture files of a drop or a file box that the app takes (JPEG, PNG, WebP). */
export function pictureFiles(files: FileList | null): File[] {
  return Array.from(files ?? []).filter((file) => PICTURE_TYPES.split(",").includes(file.type));
}

/** Uploads pictures one by one; the server checks them and keeps each picture once. */
export async function uploadPictures(files: File[]): Promise<Picture[]> {
  const uploaded: Picture[] = [];
  for (const file of files) {
    if (file.size > PICTURE_MAX_MB * 1024 * 1024)
      throw new Error(`${file.name} is ${sizeText(file.size)}; a picture can be at most ${PICTURE_MAX_MB} MB.`);
    uploaded.push(await uploadFile<Picture>("/pictures", file));
  }
  return uploaded;
}

/** Files are being dragged (before the drop, browsers tell only that, and each file's type). */
export const draggingFiles = (event: DragEvent) => Array.from(event.dataTransfer.types).includes("Files");

/** Pictures are among the dragged files (a drag of text files only does not light up a prompt). */
function draggingPictures(event: DragEvent): boolean {
  const items = Array.from(event.dataTransfer.items ?? []);
  if (!items.length) return draggingFiles(event);
  return items.some((item) => item.kind === "file" && PICTURE_TYPES.split(",").includes(item.type));
}

/** Drop pictures onto a prompt box: the handlers for its outer element, and whether pictures are over it
 * (to light it up). A drop of pictures only stops here, so the window's own drop (new prompts) does not add
 * them again; a drop with other files goes on to the window, which adds them all as new prompts. */
export function usePictureDrop(onFiles: (files: File[]) => void, readOnly: boolean) {
  const [over, setOver] = useState(false);
  if (readOnly) return { over: false, handlers: {} };
  return {
    over,
    handlers: {
      onDragOver: (event: DragEvent) => {
        if (!draggingPictures(event)) return;
        event.preventDefault(); // the window's handler sees this and does not light up itself
        setOver(true);
      },
      onDragLeave: (event: DragEvent) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOver(false);
      },
      onDrop: (event: DragEvent) => {
        setOver(false);
        const files = pictureFiles(event.dataTransfer.files);
        if (!files.length || files.length < event.dataTransfer.files.length) return;
        event.preventDefault();
        event.stopPropagation();
        onFiles(files);
      },
    },
  };
}

function pictureLabel(picture: Picture | undefined): string {
  return picture ? `${picture.width}×${picture.height} · ${sizeText(picture.size)}` : "…";
}

/** The pictures of one prompt as small chips under its text: a tiny preview, "Picture N", its size and a
 * remove cross. A click on the chip opens the picture in a new tab. */
export function PromptPictures({
  ids,
  info,
  number,
  readOnly,
  onRemove,
}: {
  ids: number[];
  info: Record<number, Picture>;
  /** The prompt's number, for labels. */
  number: number;
  readOnly: boolean;
  onRemove: (place: number) => void;
}) {
  if (!ids.length) return null;
  return (
    <ul className="prompt-pictures" aria-label={`Pictures of prompt ${number}`}>
      {ids.map((id, place) => (
        <li key={`${id}-${place}`} className="picture-chip">
          <a href={`/api/pictures/${id}`} target="_blank" rel="noreferrer" title="Open the picture in a new tab">
            <img src={`/api/pictures/${id}`} alt="" loading="lazy" />
            <span>
              <b>Picture {place + 1}</b> {pictureLabel(info[id])}
            </span>
          </a>
          {!readOnly && (
            <button
              type="button"
              className="picture-remove"
              aria-label={`Remove picture ${place + 1} of prompt ${number}`}
              title="Remove this picture"
              onClick={() => onRemove(place)}
            >
              <X />
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

/** Small icon button beside a prompt's text: choose pictures for it (they can also be dropped on the prompt). */
export function AddPicturesButton({
  count,
  number,
  busy,
  onAdd,
}: {
  /** Pictures the prompt has now (the button is off at the limit). */
  count: number;
  number: number;
  busy: boolean;
  onAdd: (files: File[]) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const full = count >= PICTURES_PER_PROMPT;
  const title = full
    ? `A prompt can have at most ${PICTURES_PER_PROMPT} pictures`
    : busy
      ? "Adding…"
      : "Add pictures (or drop them on this prompt)";
  return (
    <>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        accept={PICTURE_TYPES}
        aria-label={`Pictures for prompt ${number}`}
        onChange={(e) => {
          onAdd(pictureFiles(e.target.files));
          e.target.value = "";
        }}
      />
      <Button
        variant="ghost"
        size="icon-sm"
        type="button"
        className={"prompt-tool" + (busy ? " busy" : "")}
        disabled={busy || full}
        title={title}
        aria-label={`Add pictures to prompt ${number}`}
        onClick={() => input.current?.click()}
      >
        <ImagePlus />
      </Button>
    </>
  );
}
