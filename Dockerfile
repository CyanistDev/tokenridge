# syntax=docker/dockerfile:1

# ---- Stage 1: build the web UI ----
FROM node:22-alpine AS ui
WORKDIR /ui
# Dependencies first, so this layer is cached until package files change.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# Version shown in the app: empty = the development version from package.json; release builds pass the
# public number (docker build --build-arg APP_VERSION=0.1.0).
ARG APP_VERSION=""
RUN APP_VERSION="$APP_VERSION" npm run build

# ---- Stage 2: install Python packages and the benchmark engines ----
FROM python:3.12-slim AS deps
# Fixed versions of the third-party benchmark engines, so every build gives the
# same tools. To update, change the numbers here (or pass --build-arg) and rebuild:
#   docker compose build --build-arg GUIDELLM_VERSION=0.9.0 --build-arg AIPERF_VERSION=0.14.0
# Use "latest" to take the newest release.
ARG GUIDELLM_VERSION=0.8.1
ARG AIPERF_VERSION=0.14.0
# GuideLLM needs PyTorch only to load prompt data: the CPU build avoids ~4 GB of GPU libraries.
# Installed first, so this big layer stays cached when requirements.txt changes.
RUN pip install --no-cache-dir --prefix=/install torch --index-url https://download.pytorch.org/whl/cpu
COPY backend/requirements.txt .
RUN spec() { if [ "$2" = "latest" ]; then echo "$1"; else echo "$1==$2"; fi; } \
    && PYTHONPATH=/install/lib/python3.12/site-packages pip install --no-cache-dir --prefix=/install \
       --extra-index-url https://download.pytorch.org/whl/cpu \
       -r requirements.txt "$(spec guidellm "$GUIDELLM_VERSION")" "$(spec aiperf "$AIPERF_VERSION")"

# ---- Stage 3: the image that runs (no Node, no build tools) ----
FROM python:3.12-slim
ARG APP_VERSION=""
ENV APP_VERSION="$APP_VERSION" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/data \
    CA_CERTS_DIR=/certs \
    HOME=/home/app
# Run as a normal user, not root. /data holds the SQLite file.
# The engines keep small caches in the home folder.
RUN groupadd -r app && useradd -r -g app -m app \
    && mkdir /data /certs && chown app:app /data
WORKDIR /app
COPY --from=deps /install /usr/local
COPY backend/app ./app
# Licence of TokenRidge and of the third-party parts it ships (built-in prompts).
COPY LICENSE THIRD_PARTY_NOTICES.md ./legal/
COPY licenses ./legal/licenses
COPY --from=ui /ui/dist ./static
USER app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)"
# One worker on purpose: the benchmark queue lives in this process.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
