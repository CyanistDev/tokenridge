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
