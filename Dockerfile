# syntax=docker/dockerfile:1
#
# Two images from one file:
#   docker build --target app   -t tokenridge:local .          the web app (UI, API, database, results)
#   docker build --target agent -t tokenridge-agent:local .    the agent that runs the benchmarks
# Release builds pass the public version to both: --build-arg APP_VERSION=0.1.0

# Fixed versions of the third-party benchmark engines, so every build gives the same tools. To update,
# change the numbers here (or pass --build-arg) and rebuild. "latest" = the newest release.
# The app image has no engines; it shows these numbers (Show command, Settings).
ARG GUIDELLM_VERSION=0.9.0
ARG AIPERF_VERSION=0.15.0
# kubectl and helm for the agent's kubectl / helm tasks (static binaries, checksums checked).
ARG KUBECTL_VERSION=v1.37.4
ARG HELM_VERSION=v4.3.3
# Base images at exact versions, so a rebuild never picks up a new base by itself. To update, change
# these, rebuild, and scan both images with Trivy.
ARG NODE_IMAGE=node:22.24.0-alpine3.25
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie

# ---- Stage 1: build the web UI ----
FROM ${NODE_IMAGE} AS ui
WORKDIR /ui
# Dependencies first, so this layer is cached until package files change.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# Version shown in the app: empty = the development version from package.json.
ARG APP_VERSION=""
RUN APP_VERSION="$APP_VERSION" npm run build

# ---- Stage 2: Python packages of the app (no engines) ----
FROM ${PYTHON_IMAGE} AS app-deps
COPY backend/requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ---- Stage 3: Python packages of the agent: the engines ----
FROM ${PYTHON_IMAGE} AS agent-deps
ARG GUIDELLM_VERSION
ARG AIPERF_VERSION
# GuideLLM needs PyTorch only to load prompt data: the CPU build avoids ~4 GB of GPU libraries.
# Installed first, so this big layer stays cached when the requirements change. Only this line uses
# the PyTorch index; the rest comes from PyPI alone, so no package can come from the wrong index.
RUN pip install --no-cache-dir --prefix=/install torch --index-url https://download.pytorch.org/whl/cpu
COPY backend/requirements-agent.txt .
RUN spec() { if [ "$2" = "latest" ]; then echo "$1"; else echo "$1==$2"; fi; } \
    && PYTHONPATH=/install/lib/python3.12/site-packages pip install --no-cache-dir --prefix=/install \
       -r requirements-agent.txt "$(spec guidellm "$GUIDELLM_VERSION")" "$(spec aiperf "$AIPERF_VERSION")"
# AIPerf's "builtin" tokenizer is tiktoken's o200k_base, which tiktoken downloads from
# openaipublic.blob.core.windows.net on first use. Fetched here (tiktoken checks its hash), so runs never
# need the internet; the agent image points TIKTOKEN_CACHE_DIR at it.
RUN PYTHONPATH=/install/lib/python3.12/site-packages TIKTOKEN_CACHE_DIR=/tiktoken \
    python -c "import tiktoken; tiktoken.get_encoding('o200k_base')" \
    && ls /tiktoken/*
# Files the engines never use at run time: compiled caches (made again when needed), the packages'
# own test suites, C headers and static libraries for building extensions, docs and man pages.
RUN cd /install \
    && find . -depth -type d -name __pycache__ -exec rm -rf {} + \
    && find lib/python3.12/site-packages -depth -type d \( -name tests -o -name test \) -exec rm -rf {} + \
    && rm -rf lib/python3.12/site-packages/torch/include share/doc share/man \
    && find . -name "*.a" -delete

# ---- Stage 4: kubectl and helm for the agent (downloaded, checksums checked) ----
FROM ${PYTHON_IMAGE} AS agent-tools
ARG KUBECTL_VERSION
ARG HELM_VERSION
ARG TARGETARCH=amd64
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /tools
RUN curl -fsSLo kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl" \
    && echo "$(curl -fsSL "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl.sha256")  kubectl" \
       | sha256sum -c - \
    && curl -fsSLo helm.tgz "https://get.helm.sh/helm-${HELM_VERSION}-linux-${TARGETARCH}.tar.gz" \
    && echo "$(curl -fsSL "https://get.helm.sh/helm-${HELM_VERSION}-linux-${TARGETARCH}.tar.gz.sha256sum" | cut -d' ' -f1)  helm.tgz" \
       | sha256sum -c - \
    && tar -xzf helm.tgz --strip-components=1 "linux-${TARGETARCH}/helm" \
    && chmod 755 kubectl helm && rm helm.tgz

# ---- The agent image ----
FROM ${PYTHON_IMAGE} AS agent
ARG APP_VERSION=""
ENV APP_VERSION="$APP_VERSION" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/home/agent \
    TIKTOKEN_CACHE_DIR=/usr/local/share/tiktoken \
    TOKENRIDGE_WORK_DIR=/work
# Debian security updates of the base image, then a normal user. The engines keep small caches in the
# home folder; runs write their prompt files to /work (a disk volume; /tmp when it is not writable).
# pip is not needed to run: removed (bash, cat and the usual tools stay).
# curl is for curl tasks; kubectl and helm come from the agent-tools stage.
# tini runs first and reaps processes left behind by engines and tasks (AIPerf's helpers outlive a
# stopped run; without it they stay as zombies until the agent restarts). -e 143: a normal stop exits 0.
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends curl tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r -g 999 agent && useradd -r -u 999 -g agent -m agent \
    && mkdir /work && chown agent:agent /work \
    && python -m pip uninstall -y -q pip \
    && rm -rf /root/.cache
WORKDIR /agent
COPY --from=agent-deps /install /usr/local
COPY --from=agent-tools /tools/kubectl /tools/helm /usr/local/bin/
COPY --from=agent-deps /tiktoken /usr/local/share/tiktoken
# Only the shared code the agent needs (stage plans, engine commands, statistics, metrics, CAs).
COPY backend/app/__init__.py backend/app/engines.py backend/app/stats.py backend/app/vllm_metrics.py backend/app/tls.py \
     backend/app/tool_process.py backend/app/tool_commands.py ./app/
COPY backend/agent ./agent
COPY LICENSE THIRD_PARTY_NOTICES.md ./legal/
COPY licenses ./legal/licenses
# A number, not the name: Kubernetes' runAsNonRoot can only check a numeric user.
USER 999:999
ENTRYPOINT ["tini", "-e", "143", "--"]
CMD ["python", "-m", "agent.main"]

# ---- The app image (the default target) ----
FROM ${PYTHON_IMAGE} AS app
ARG APP_VERSION=""
ARG GUIDELLM_VERSION
ARG AIPERF_VERSION
ENV APP_VERSION="$APP_VERSION" \
    GUIDELLM_VERSION="$GUIDELLM_VERSION" \
    AIPERF_VERSION="$AIPERF_VERSION" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/data \
    CA_CERTS_DIR=/certs \
    HOME=/home/app \
    MALLOC_ARENA_MAX=2
# MALLOC_ARENA_MAX: without it every request thread gets its own memory pool that is never given back
# (100 people at once: 0.85 GB left in use even with no data, 0.23 GB with it, same speed).
# Run as a normal user, not root. /data holds the SQLite file. pip is not needed to run: removed.
# tini reaps processes left behind by kubectl, helm and curl tasks (see the agent stage).
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y -q pip && rm -rf /root/.cache \
    && groupadd -r -g 999 app && useradd -r -u 999 -g app -m app \
    && mkdir /data /certs && chown app:app /data
WORKDIR /app
COPY --from=app-deps /install /usr/local
COPY backend/app ./app
# Licence of TokenRidge and of the third-party parts it ships (built-in prompts).
COPY LICENSE THIRD_PARTY_NOTICES.md ./legal/
COPY licenses ./legal/licenses
COPY --from=ui /ui/dist ./static
# A number, not the name: Kubernetes' runAsNonRoot can only check a numeric user.
USER 999:999
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)"
# One worker on purpose: the dispatcher's job tokens and checks live in this process.
ENTRYPOINT ["tini", "-e", "143", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
