# Smriti

Smriti is v1 of Eko's Conversation Intelligence & Organizational Memory Platform.

A desktop app records meetings: online meetings as two separate tracks (system audio and microphone), or in-room meetings with the microphone only. After the meeting, the backend:

- transcribes the audio (English, Hindi, Hinglish)
- labels speakers
- writes a summary with decisions, commitments, and action items
- stores everything

An agent then answers questions about past meetings and documents, citing its sources.

Everything runs on-premises. No cloud AI APIs are used. **v1 is localhost-only**: only Postgres runs in Docker; the backend and worker run directly on your machine.

## Repository layout

| Path        | Description                                  |
|-------------|----------------------------------------------|
| `backend/`  | FastAPI service (Python 3.11, SQLAlchemy, Alembic); storage and job-queue interfaces |
| `worker/`   | Worker process that runs pipeline jobs from the Postgres `jobs` table |
| `web/`      | React + TypeScript review app (Vite)         |
| `desktop/`  | Tauri recorder app (Windows first)           |
| `indexer/`  | Document indexer for the mounted file share  |
| `eval/`     | Benchmarks and evaluation scripts            |

## Prerequisites

- Docker with the Compose plugin (`docker compose version` should work)
- [uv](https://github.com/astral-sh/uv) (it installs Python 3.11 for you)
- Node.js (for `web/` and `desktop/`)
- Rust toolchain (for `desktop/`)
- An OpenAI-compatible LLM endpoint (Ollama for dev, vLLM for production)

## Getting started

```bash
make dev
```

That one command:

1. starts Postgres + pgvector in Docker (and creates `.env` from `.env.example` on the first run),
2. applies any pending database migrations,
3. runs the backend (http://127.0.0.1:8000, auto-reloads on code changes), the worker and the review web app (http://127.0.0.1:5173) together, with each log line labelled:

```text
backend | INFO:     Application startup complete.
worker  | ... INFO smriti_worker.runner: worker started; polling every 3.0s for stages: ['ping']
```

Press **Ctrl+C** to stop the backend and worker cleanly (the worker finishes its current job first; press Ctrl+C again to force). The trailing `make: *** [...] Interrupt` line is normal. Postgres keeps running until `make down`.

Check it from another terminal with `make health` (expects `{"status":"ok",...}`).

### Running pieces separately

```bash
make up          # Postgres only
make migrate     # apply migrations
make backend     # backend only, in this terminal
make worker      # worker only, in this terminal
make down        # stop Postgres (data stays in a Docker volume)
```

Change `POSTGRES_PASSWORD` in `.env` before the first run; Postgres stores it on first start. If port 5432 is already in use on your machine (e.g. a system PostgreSQL), set `POSTGRES_PORT=5433` in `.env`.

### Speech models

The worker runs two local models. faster-whisper (speech recognition) downloads itself into `data/models` on first use. The speaker diarization models (~32 MB, checksummed) need one command:

```bash
make diarization-models
```

After a recording is completed the worker transcribes it (`transcribe`), then labels speakers (`diarize`): a new transcript version where lines carry anonymous labels such as "Speaker 1". To diarize meetings transcribed before that stage existed, or after installing the models late, run `uv run python -m smriti_worker backfill-diarize`.

### Summaries (LLM)

After speakers are labelled the worker summarizes the meeting (`summarize`) with an on-premises LLM behind an OpenAI-compatible endpoint, set by `LLM_BASE_URL` and `LLM_MODEL` in `.env`. In dev that is [Ollama](https://ollama.com):

```bash
ollama pull qwen2.5:7b-instruct   # or qwen2.5:3b-instruct on a laptop with little RAM
```

The summary lists summary points, decisions, commitments and action items. Every item cites the transcript lines it rests on (click a citation in the web app to jump to the line); an owner or deadline is kept only if the cited lines say it, otherwise it shows as "unknown". Every LLM call goes through one gateway that records an immutable snapshot (exact prompt, template version, model, token counts, latency, output) in the `llm_snapshots` table; prompts are versioned template files in `backend/src/smriti_backend/llm/prompts/`. What was dropped for lack of evidence is kept in storage next to the summary. If the LLM was down or misconfigured, fix it and run `uv run python -m smriti_worker backfill-summarize`.

To check that the worker picks up jobs, run `uv run python -m smriti_worker enqueue ping '{"hello": "world"}'` and watch the worker log.

### Web app

The review app lives in `web/` (React + TypeScript + Vite). `make dev` starts it; on its own it's `make web`, then open http://127.0.0.1:5173 and sign in. It lists meetings, uploads a meeting's audio tracks, shows the summary with citations and the transcript (click a line to hear it), searches every transcript you can access, manages sharing, and lets admins manage people.

The dev server proxies `/api` to the backend, so no CORS setup is needed. If your backend isn't on port 8000, copy `web/.env.example` to `web/.env` and set `SMRITI_API_URL`. Fonts and icons are bundled, so the app works fully offline. `make web-test` type-checks and runs its tests; `make web-build` builds it into `web/dist`.

Desktop recorder: _to be filled in as it is built._

### What runs where

| Component | How it runs     | Address / location             | Notes |
|-----------|-----------------|--------------------------------|-------|
| postgres  | Docker          | 127.0.0.1:`POSTGRES_PORT` (5432) | pgvector enabled by the first migration |
| backend   | host, `uv`      | http://127.0.0.1:8000          | `/health` checks the database and storage (503 if either fails) |
| worker    | host, `uv`      | –                              | Polls `jobs` every `WORKER_POLL_INTERVAL_SECONDS`, retries with backoff |
| web       | host, Node      | http://127.0.0.1:5173          | Vite dev server; `/api` is proxied to the backend |
| storage   | host filesystem | `STORAGE_DIR` (`./data/storage`) | Accessed only through the `Storage` interface |

## Users and login

Create the first admin (prompts for a username, then the password twice; minimum 12 characters):

```bash
make create-admin
```

Then log in and call the API (interactive docs at http://127.0.0.1:8000/docs):

```bash
curl -s -X POST http://127.0.0.1:8000/auth/login \
  -H 'content-type: application/json' \
  -d '{"username": "alice", "password": "..."}'
# -> {"access_token": "...", "refresh_token": "...", "token_type": "bearer", "expires_in": 900}

curl -s http://127.0.0.1:8000/auth/me -H "Authorization: Bearer <access_token>"
```

| Endpoint | Who | What |
|----------|-----|------|
| `POST /auth/login` | anyone | username + password → access + refresh token |
| `POST /auth/refresh` | anyone with a refresh token | new token pair (the old refresh token stops working) |
| `GET /auth/me` | logged in | current user |
| `GET/POST /admin/users`, `PATCH /admin/users/{id}` | admin | list, create, change role / deactivate / reset password |
| `POST /conversations`, `GET /conversations` | logged in | create; list only the conversations you can access |
| `GET /conversations/{id}`, `GET /conversations/{id}/segments` | viewer+ or admin | read |
| `GET /search?q=...` | logged in | keyword search over transcripts you can access |
| `POST /conversations/{id}/shares`, `DELETE /conversations/{id}/shares/{user_id}` | owner | share as `viewer` or `editor`, or revoke |

Roles: `admin` manages users and can view and edit every conversation (but only the owner can share it); `member` sees only conversations they own or that were shared with them. Every read, edit, share, export, deletion and login attempt is written to the `audit_log` table.

## Development

Python dependencies are managed with uv as a workspace (`backend`, `worker`).
Configuration lives in `backend/src/smriti_backend/settings.py`; every variable must also be in `.env.example`.

```bash
uv sync                  # install everything, including dev tools
make lint                # ruff check + format check
make format              # auto-fix
make test                # unit tests (no services needed)
make test-integration    # also tests against Postgres (needs `make up`; uses a separate *_test database)
```

New migration: `uv run alembic -c backend/alembic.ini revision -m "..."`
New pipeline stage: add a handler to `HANDLERS` in `worker/src/smriti_worker/stages.py`.

See [CLAUDE.md](CLAUDE.md) for project rules and conventions.
