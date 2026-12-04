# Third-party notices

TokenRidge itself is licensed under the Sustainable Use License 1.0 (see `LICENSE`).
The parts below come from other projects and keep their own licences.

## Built-in benchmark prompts

### MT-Bench (`backend/app/builtin_prompts/mt_bench.json`)

- Source: the MT-Bench questions of FastChat, `fastchat/llm_judge/data/mt_bench/question.jsonl`,
  https://github.com/lm-sys/FastChat
- Licence: Apache License 2.0, full text in `licenses/FastChat-Apache-2.0.txt`.
- Changes: only the first turn of each two-turn question is kept, and each is stored as a
  prompt with a name and description.

### HumanEval (`backend/app/builtin_prompts/humaneval.json`)

- Source: `data/HumanEval.jsonl.gz` of https://github.com/openai/human-eval
- Licence: MIT License, Copyright (c) OpenAI, full text in `licenses/HumanEval-MIT.txt`.
- Changes: each task's function signature and docstring is kept, with the line "Complete the
  following Python function. Reply with the code only." added before it.

### GSM8K - Math word problems (`backend/app/builtin_prompts/gsm8k.json`)

- Source: the test set of GSM8K, https://github.com/openai/grade-school-math (downloaded from
  https://huggingface.co/datasets/openai/gsm8k, `main/test-00000-of-00001.parquet`)
- Licence: MIT License, Copyright (c) 2021 OpenAI, full text in `licenses/GSM8K-MIT.txt`.
- Changes: only the questions are kept (no answers), each with the line "Solve it step by step and end
  with the final number." added after it.

### MMLU - Multiple-choice questions (`backend/app/builtin_prompts/mmlu.json`)

- Source: the test set of MMLU (Hendrycks et al., "Measuring Massive Multitask Language Understanding"),
  https://github.com/hendrycks/test (downloaded from https://huggingface.co/datasets/cais/mmlu,
  `all/test-00000-of-00001.parquet`)
- Licence: MIT License, Copyright (c) 2020 Dan Hendrycks, full text in `licenses/MMLU-MIT.txt`.
- Changes: 20 questions per subject (a fixed random sample), each with its four options as A-D and the
  line "Answer with the letter of the correct option."; no answers.

### UltraChat - Everyday chats (`backend/app/builtin_prompts/ultrachat.json`)

- Source: UltraChat 200k, https://huggingface.co/datasets/HuggingFaceH4/ultrachat_200k
  (`data/test_sft-00000-of-00001-*.parquet`), a filtered version of UltraChat,
  https://github.com/thunlp/UltraChat (Tsinghua University; the chats were generated with ChatGPT)
- Licence: MIT License (the dataset's licence on Hugging Face; UltraChat: Copyright (c) 2023 THUNLP),
  full text in `licenses/UltraChat-MIT.txt`.
- Changes: only the first message of each chat; 5,000 of them (a fixed random sample of the messages up
  to 6,000 characters, duplicates removed); 14 messages whose source text was broken (a lost
  character, accents read with the wrong encoding, a control character) swapped for other messages of the same file.

### CLEVR - Picture questions (`backend/app/builtin_prompts/clevr.json`, `backend/app/builtin_prompts/clevr/`)

- Source: CLEVR v1.0, https://cs.stanford.edu/people/jcjohns/clevr/ (validation pictures and questions);
  Justin Johnson, Bharath Hariharan, Laurens van der Maaten, Li Fei-Fei, C. Lawrence Zitnick and Ross
  Girshick, "CLEVR: A Diagnostic Dataset for Compositional Language and Elementary Visual Reasoning", CVPR 2017.
- Licence: Creative Commons Attribution 4.0 International (CLEVR (c) 2017, Facebook, Inc.), full text in
  `licenses/CLEVR-CC-BY-4.0.txt`.
- Changes: 21 of the validation pictures, saved as JPEG (quality 90) instead of PNG; 15 of their questions
  with "Answer briefly." added; 3 questions comparing two pictures written for this app; no answers.

## Software the app runs

The Docker image installs GuideLLM, NVIDIA AIPerf, FastAPI, React and other open-source
packages. Each keeps its own licence; the licence files of the Python packages stay next to them
in the image (`site-packages/<package>.dist-info/`). Almost all are MIT, BSD, ISC or Apache-2.0.
**Changed:** GuideLLM 0.8.1 (Apache-2.0, https://github.com/vllm-project/guidellm) in the agent image. Its file
`guidellm/scheduler/worker_group.py` has two of GuideLLM's own later fixes, so a run always shuts down
([#1476](https://github.com/vllm-project/guidellm/pull/1476), [#1543](https://github.com/vllm-project/guidellm/pull/1543)),
and a note at its top; the change is in `backend/patches/guidellm-0.8.1-shutdown.patch`. Its licence is in
`site-packages/guidellm-0.8.1.dist-info/licenses/`.

These are under other licences and are used **unchanged**:

- **psycopg and psycopg-binary 3** (PostgreSQL driver): GNU LGPL 3.0 only.
    - **Use:** loaded as a separate library; TokenRidge does not change it. It can be replaced by
      another version of psycopg (e.g. `pip install` in the image) without changing TokenRidge.
    - **Source:** https://github.com/psycopg/psycopg (and every release on PyPI).
    - **Texts:** `licenses/psycopg-LGPL-3.0.txt` and the GNU GPL 3.0 it refers to, `licenses/GPL-3.0.txt`.
- **certifi** (trusted CA list): Mozilla Public License 2.0. Source on PyPI and https://github.com/certifi/python-certifi;
  notice in `licenses/certifi-NOTICE.txt`, licence text in `licenses/MPL-2.0.txt`.
- **orjson** (JSON library): parts under MPL 2.0, the rest Apache-2.0 or MIT. Source: https://github.com/ijl/orjson;
  `licenses/MPL-2.0.txt`.
- **tqdm** (progress bars, used by the engines): MPL 2.0 and MIT. Source: https://github.com/tqdm/tqdm;
  `licenses/tqdm-LICENCE.txt`.

The base system of the image is Debian (the official `python:3.12-slim` image); its packages keep
their licences in `/usr/share/doc/` in the image, and their sources are available from Debian.

## Software in the web page

The web page bundles React, Recharts, react-select, dnd-kit, TanStack, react-markdown and other packages (MIT,
ISC, BSD or 0BSD). Their names, versions and licence texts are listed in
`third-party-licenses.txt`, made when the page is built and served by the app at
`/third-party-licenses.txt` (linked from the About page).
