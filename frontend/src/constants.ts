// Fixed values: text limits, addresses, engine names.

/** Longest run, suite and endpoint name (the server refuses longer ones); lists and charts are laid out for it. */
export const NAME_MAX = 50;

/** The optional label of one endpoint line in the New run window. */
export const LABEL_MAX = 30;

/** Longest notes or description (the API refuses more). The boxes show a live count, like the names. */
export const TEXT_MAX = 500;

/** The guide (setup and use), hosted outside the app (source: the tokenridge-docs repository). */
export const DOCS_URL = "https://tokenridge-docs.ibahadirsoylu.com";

/** The full licence text, on the guide site. */
export const LICENSE_URL = `${DOCS_URL}/license/`;

export const ENGINE_LABELS: Record<string, string> = {
  guidellm: "GuideLLM",
  aiperf: "NVIDIA AIPerf",
  builtin: "Built-in (retired)",
};

export const PROMPT_MAX = 1_000_000;

/** Pictures on a prompt (image prompt sets): at most this many, each up to PICTURE_MAX_MB (pictures.py). */
export const PICTURES_PER_PROMPT = 4;
export const PICTURE_MAX_MB = 10;
export const PICTURE_TYPES = "image/jpeg,image/png,image/webp";
