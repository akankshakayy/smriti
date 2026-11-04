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

After a recording is completed the worker transcribes it (`transcribe`), then labels speakers (`diarize`): a new transcript version where lines carry anonymous labels such as "Speaker 1". In an online meeting the mic is the person recording, labelled "Me"; when the mic picked up the remote side from the speakers (no headphones), that echo is left out of the labelled version so each remote line appears once (`ECHO_*` in `.env`; the raw transcript keeps everything). To diarize meetings transcribed before that stage existed, or after installing the models late, run `uv run python -m smriti_worker backfill-diarize`.

### Summaries (LLM)

After speakers are labelled the worker summarizes the meeting (`summarize`) with an on-premises LLM behind an OpenAI-compatible endpoint, set by `LLM_BASE_URL` and `LLM_MODEL` in `.env`. In dev that is [Ollama](https://ollama.com):

```bash
ollama pull qwen2.5:7b   # on the LLM server (see below); qwen2.5:3b-instruct on a small laptop
```

The summary lists summary points, decisions, commitments and action items. Every item cites the transcript lines it rests on (click a citation in the web app to jump to the line); an owner or deadline is kept only if the cited lines say it, otherwise it shows as "unknown". Every LLM call goes through one gateway that records an immutable snapshot (exact prompt, template version, model, token counts, latency, output) in the `llm_snapshots` table; prompts are versioned template files in `backend/src/smriti_backend/llm/prompts/`. What was dropped for lack of evidence is kept in storage next to the summary. If the LLM was down or misconfigured, fix it and run `uv run python -m smriti_worker backfill-summarize`.

### The LLM server (Ollama on the rack server)

In dev the model does not run on your laptop: Ollama runs on the rack server, listening **only on the server's `127.0.0.1:11434`** (never `0.0.0.0`, so it is not reachable from the network). Your laptop reaches it through an SSH tunnel, so `LLM_BASE_URL` stays `http://127.0.0.1:11434/v1` and the app does not care that the model is remote.

1. Put the server's SSH login in `.env` (never commit it; `.env` is git-ignored): `LLM_SERVER_HOST`, `LLM_SERVER_PORT`, `LLM_SERVER_USER`. Best is an SSH key: run `ssh-copy-id -p <port> <user>@<host>` once in a normal terminal and leave `LLM_SERVER_PASSWORD` empty. If you must use a password, put it in `LLM_SERVER_PASSWORD`; the tunnel hands it to ssh through `SSH_ASKPASS` (`scripts/llm_askpass.sh`) and never prints it or writes it anywhere else.
2. Free port 11434 on your laptop. A local Ollama installed as a system service holds it: `sudo systemctl disable --now ollama` (undo with `sudo systemctl enable --now ollama`).
3. Open the tunnel:

```bash
make llm-tunnel          # opens it in the background
make llm-tunnel-status   # is it up, and does Ollama answer through it?
make llm-tunnel-down     # closes it
```

`make dev` prints a large warning if the tunnel is not up: either nothing answers on port 11434 (summaries will fail) or a local LLM does (summaries run on your laptop, not the server). The server has no GPU, so one summary call can take minutes: keep `LLM_TIMEOUT_SECONDS` at 600 or more.

**On the server** everything lives in `~/conversational_intelligence`, installed without sudo:

| Path | What |
|------|------|
| `ollama/` | Ollama, a pinned release binary (version in `ollama/VERSION`; v0.40.13), checksum-verified |
| `models/` | the models (`OLLAMA_MODELS`); today `qwen2.5:7b` |
| `ollama.env` | its settings: `OLLAMA_HOST=127.0.0.1:11434`, `OLLAMA_CONTEXT_LENGTH=16384`, `OLLAMA_KEEP_ALIVE=30m` |
| `logs/ollama.log` | the server log |
| `start.sh`, `stop.sh`, `status.sh` | control scripts |

It runs as the systemd **user** service `ollama-ci.service` (`~/.config/systemd/user/`). Linger is enabled for the account, so it keeps running after you log out and starts again when the server reboots. To restart it, or after changing `ollama.env`:

```bash
ssh -p <port> <user>@<host>
~/conversational_intelligence/stop.sh && ~/conversational_intelligence/start.sh
# or: systemctl --user restart ollama-ci.service
~/conversational_intelligence/status.sh     # service state, address, version, models, last log lines
```

To upgrade Ollama, download another release's `ollama-linux-amd64.tar.zst` from the official GitHub releases, check it against that release's `sha256sum.txt`, extract it over `ollama/`, update `ollama/VERSION` and restart.

To check that the worker picks up jobs, run `uv run python -m smriti_worker enqueue ping '{"hello": "world"}'` and watch the worker log.

### Web app

The review app lives in `web/` (React + TypeScript + Vite). `make dev` starts it; on its own it's `make web`, then open http://127.0.0.1:5173 and sign in. It lists meetings, uploads a meeting's audio tracks, shows the summary with citations and the transcript (click a line to hear it), searches every transcript you can access, manages sharing, and lets admins manage people.

The dev server proxies `/api` to the backend, so no CORS setup is needed. If your backend isn't on port 8000, copy `web/.env.example` to `web/.env` and set `SMRITI_API_URL`. Fonts and icons are bundled, so the app works fully offline. `make web-test` type-checks and runs its tests; `make web-build` builds it into `web/dist`.

### Search

After speakers are labelled, the worker indexes the meeting (`index`): its current transcript is cut into speaker turns (about 30-60 seconds), embedded with **bge-m3 on the LLM server** (through the tunnel; nothing heavy runs on your laptop) and stored in pgvector. Search combines Postgres full-text and fuzzy matching, which treats Devanagari and Roman spellings of a word (and every spelling of a glossary term) as the same, with meaning-based search, fused by reciprocal rank fusion. Permissions are part of both queries.

```bash
# on the LLM server, once:  ollama pull bge-m3
make llm-tunnel                                      # embeddings and the LLM go to the server
uv run python -m smriti_worker backfill-index        # index meetings transcribed before search existed
```

Renaming a speaker or re-transcribing a meeting re-indexes it automatically.

### Context engine

Prompts are built by one context assembler from three layers: global (the glossary and people directory, managed by admins), workspace (a team's pinned notes and meetings) and session (the meeting or question). Only glossary terms and people the meeting actually mentions are included, matched across Devanagari and Roman spellings, and each layer has a token budget (`CONTEXT_*_TOKENS`). Long meetings are condensed once into cached hierarchical summaries that keep citing transcript lines.

Token counts are exact with the model's tokenizer:

```bash
make llm-tokenizer                                  # Qwen2.5's tokenizer.json (~7 MB, checksummed)
uv run python -m smriti_backend.cli token-gap       # counters vs real counts stored in llm_snapshots
```

Summaries do not use the engine yet (`CONTEXT_ENGINE_FOR_SUMMARIES=false`); that waits for the summary golden set.

### Evaluation

`make eval` scores speech recognition and diarization on the golden set in `eval/golden/asr/`: WER and CER (with Devanagari and Roman spellings of a word treated as the same), seconds of missed speech, diarization error rate and real-time factor. Each run is saved with its timestamp, git commit and ASR settings in `eval/results/asr/`. To add a sample from a recording, `make eval-draft CONVERSATION=<id> SAMPLE=<name>`, then correct the draft by hand. See [`eval/README.md`](eval/README.md).

The golden data (meeting audio, reference transcripts, search questions) is **never in git**: `.gitignore` keeps only READMEs and format schemas under `eval/golden/`. It is stored and backed up on Eko's server, in `~/conversational_intelligence/eval-data` (private), over the same SSH login as the LLM tunnel:

```bash
make eval-sync        # copy newer files both ways; nothing is ever deleted
make eval-sync-push   # this machine -> server
make eval-sync-pull   # server -> this machine (a new laptop)
```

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
| `GET /search?q=...` | logged in | hybrid search (keyword across Devanagari/Roman spellings + meaning) over meetings you can access; filters `from`, `to`, `speaker`, `person_id`, `workspace_id`, `conversation_id`; `mode=hybrid\|keyword\|vector` |
| `GET /conversations/{id}/speakers`, `PUT /conversations/{id}/speakers/{label}` | viewer+ / editor+ | names a person gave anonymous speaker labels (re-indexes search) |
| `POST /conversations/{id}/shares`, `DELETE /conversations/{id}/shares/{user_id}` | owner | share as `viewer` or `editor`, or revoke |
| `GET /conversations/{id}/status` | viewer+ or admin | each pipeline stage's state (`not_started`, `pending`, `running`, `succeeded`, `failed`), attempts and last error; overall `state` is `running` while anything is queued |
| `POST /conversations/{id}/stages/{stage}/retry` | editor+ or admin | queue a failed stage again (409 unless its newest job failed) |
| `POST /telemetry/events` | logged in | record what someone did with the output (`answer_copied`, `summary_accepted`, edits with `before`/`after`, ...); answers 202, written in the background |
| `GET /admin/events`, `/admin/events/{id}`, `/admin/telemetry/stats` | admin | telemetry events (filter by type, conversation, user) and the writer's counters |
| `GET /admin/snapshots`, `/admin/snapshots/{id}` | admin | LLM call snapshots: list (filter by purpose, template, conversation, status), then the full prompt and reply |
| `GET /approvals`, `POST /approvals/{id}/decision` | logged in (own) or admin | tool calls an agent wants to make for you: approve, reject, or approve with edited `arguments` |
| `GET /admin/agent-runs`, `/admin/agent-runs/{id}`, `/admin/approvals` | admin | agent traces (each step with its tool, arguments, result size, duration, error and LLM snapshot) and approvals |
| `GET /admin/tools`, `PATCH /admin/tools/{name}` | admin | the tool registry (risk level, JSON schema, enabled) and the per-tool kill switch |
| `GET/POST /admin/glossary`, `PATCH/DELETE /admin/glossary/{id}` | admin | the glossary (term, aliases in any script, expansion); seeded with AEPS, CSP, DMT, RM |
| `GET/POST /admin/people`, `PATCH/DELETE /admin/people/{id}` | admin | the people directory (name, aliases, role, team) |
| `GET/POST /admin/workspaces`, `PATCH/DELETE /admin/workspaces/{id}`, `PUT/DELETE /admin/workspaces/{id}/members/{user_id}` | admin | workspaces (teams) and their members |
| `GET /workspaces`, `GET /workspaces/{id}` | member | your workspaces; a workspace's members, notes and pins (pinned meetings only if you can open them) |
| `POST/PATCH/DELETE /workspaces/{id}/notes[/{note_id}]`, `POST/DELETE /workspaces/{id}/pins[/{pin_id}]` | member | pinned notes; pin a meeting you can open, or a document id (for the indexer) |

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
