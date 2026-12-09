# Smriti on eko-deploy (https://indev.eko.in/smriti/): one image for the API, the
# web app and the worker, run by `python -m smriti_backend.ops.supervisor`.
# Build context: the repository root. See docs/deployment.md.

# --- web app, built for the path it is served under ----------------------------------
FROM node:24.20.0-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
ARG VITE_BASE_PATH=/smriti/
ENV VITE_BASE_PATH=${VITE_BASE_PATH}
# The site's origin, so the sign-in link preview's image URL is absolute (14.18).
ARG VITE_SITE_ORIGIN=""
ENV VITE_SITE_ORIGIN=${VITE_SITE_ORIGIN}
RUN npm run build

# --- Python app ----------------------------------------------------------------------
FROM python:3.11.10-slim-bookworm AS app
ARG CLAUDE_CODE_VERSION=2.1.331
ARG UV_VERSION=0.5.11
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# pg_dump / pg_restore / psql 16 (backups and the restore test) from the PostgreSQL
# project's own repository: Debian bookworm ships 15, which cannot dump a 16 server.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
      -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client-16 \
 && rm -rf /var/lib/apt/lists/*

# Claude Code (LLM_PROVIDER=claude_cli, development only): the native build, pinned,
# installed by Anthropic's installer into /opt/claude; auto-update is off.
RUN HOME=/opt/claude curl -fsSL https://claude.ai/install.sh | HOME=/opt/claude bash -s ${CLAUDE_CODE_VERSION} \
 && ln -s "$(readlink -f /opt/claude/.local/bin/claude)" /usr/local/bin/claude \
 && chmod -R a+rX /opt/claude \
 && claude --version

RUN pip install --no-cache-dir "uv==${UV_VERSION}"

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/pyproject.toml
COPY worker/pyproject.toml worker/pyproject.toml
COPY eval/pyproject.toml eval/pyproject.toml
RUN uv sync --frozen --no-dev --no-install-workspace --package smriti-worker
COPY backend backend
COPY worker worker
COPY scripts/download_diarization_models.py scripts/download_diarization_models.py
RUN uv sync --frozen --no-dev --package smriti-worker \
 && .venv/bin/python scripts/download_diarization_models.py

# The on-prem fallback recognizer (plan 4.11): faster-whisper, baked into the image
# (the filesystem is read-only; HF_HUB_OFFLINE=1 at run time). `small` is the largest
# model that fits the app container's 2 GB (medium and large-v3-turbo were killed
# for memory in the benchmark on this server, reports/2026-11-24-asr-fallback.md).
ARG ASR_FALLBACK_MODEL=small
RUN .venv/bin/python -c "from faster_whisper import download_model; download_model('${ASR_FALLBACK_MODEL}', cache_dir='data/models')" \
 && chmod -R a+rX data/models

COPY --from=web /web/dist /app/web-dist

# Writable places: the volumes (initialised with this ownership) and tmpfs.
RUN mkdir -p /data/storage /data/tmp /backups /home/app \
 && chown -R 10001:10001 /data /backups /home/app

ENV PATH=/app/.venv/bin:${PATH} \
    SMRITI_ROOT=/app \
    SMRITI_IN_CONTAINER=1 \
    WEB_DIST_DIR=/app/web-dist \
    HOME=/home/app \
    TMPDIR=/data/tmp \
    DISABLE_AUTOUPDATER=1 \
    HF_HUB_OFFLINE=1 \
    PORT=8080
USER 10001
EXPOSE 8080
CMD ["python", "-m", "smriti_backend.ops.supervisor"]
