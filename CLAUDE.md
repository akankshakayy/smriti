# CLAUDE.md

Permanent context for this project. Read this before making changes.

## Project

**Smriti** is v1 of Eko's Conversation Intelligence & Organizational Memory Platform.

## v1 Goal

A desktop app records meetings:
- **Online meetings:** system audio + microphone, captured as **two separate tracks**.
- **In-room meetings:** microphone only.

After the meeting, the backend:
1. Transcribes precisely (English, Hindi, Hinglish).
2. Labels speakers.
3. Summarizes: summary, decisions, commitments, action items.
4. Stores everything.

An agent then answers questions about past meetings and documents, **with citations**.

## Architecture (monorepo)

| Path        | Purpose                                   | Stack                                                        |
|-------------|-------------------------------------------|--------------------------------------------------------------|
| `/backend`  | API and core domain logic                 | Python 3.11, FastAPI, SQLAlchemy 2.x, Alembic, Pydantic v2, `uv` |
| `/worker`   | Background jobs for the processing pipeline | Python process polling the Postgres `jobs` table           |
| `/web`      | Review app                                | React + TypeScript + Vite                                    |
| `/desktop`  | Meeting recorder (Windows first)          | Tauri (Rust + React/TS)                                      |
| `/indexer`  | Document indexer for files on a mounted file share | Python                                              |
| `/eval`     | Benchmark and evaluation scripts          | Python                                                       |

**Infra:** `docker-compose` runs only Postgres 16 + pgvector. Backend and worker run on the host with `uv`.

## v1 is localhost-only

v1 runs on one machine; scalability comes later. Two things are deliberately behind interfaces so they can be upgraded without touching callers:

- **Storage:** `smriti_backend.storage.Storage` (`save`, `open`, `delete`, `exists`), keyed by relative names like `conversations/<id>/audio/mic-<track id>.wav`. Today: `LocalFileStorage` under `STORAGE_DIR`. Later: object storage. Always get it via `get_storage()`; **never use raw file paths** for stored data. `save` refuses to overwrite unless `overwrite=True` (supports rule 2).
- **Jobs:** `smriti_backend.jobs.JobQueue` (`enqueue`, `claim_next`, `heartbeat`, `mark_succeeded`, `mark_failed`). Today: `PostgresJobQueue` on the `jobs` table, polled by a single worker process (`make worker`) that runs one stage at a time with exponential-backoff retries. Later: a real broker. Always get it via `get_job_queue()`.
  - **Leases:** a claim (`ClaimedJob.lease_token`) leases the job for `JOB_LEASE_SECONDS`; the runner renews it every `JOB_HEARTBEAT_SECONDS`. `claim_next` first takes back jobs whose lease expired (a dead worker), counting it as an attempt and failing the job when attempts run out. Only the lease holder can `heartbeat`/`mark_*` (a lost lease returns False/None), so a stale worker never records a result. Each job runs in its own spawned process (`WORKER_ISOLATE_JOBS`): past `JOB_MAX_RUNTIME_SECONDS` it is stopped as hung and retried; a crashed job process is retried; job processes exit if the worker dies. Stage handlers must stay idempotent (a taken-over job may run twice) and be module-level functions (they are pickled by name). Test-only handlers: `smriti_worker/testing.py`.
  - State machine (`jobs/states.py`): `pending → running → succeeded | failed`, plus `running → pending` for a retry. Change status only via `Job.transition()`.
  - Stage handlers live in `worker/src/smriti_worker/stages.py` (`HANDLERS`). Raise `PermanentError` to fail without retrying.
  - Pass `session=db` to `enqueue` when the job must commit atomically with the caller's changes.
  - `jobs.conversation_id` (set by `enqueue` from `payload["conversation_id"]`) links a job to its conversation. A conversation's pipeline status (`pipeline/status.py`) is each stage's **newest** job: `GET /conversations/{id}/status` per stage, `pipeline_state` on conversations. `POST /conversations/{id}/stages/{stage}/retry` queues a new job for a failed stage (failed jobs stay terminal). The web app polls only while the state is `running`.
- **LLM:** `smriti_backend.llm`. Always call `get_gateway().complete_json(prompt, purpose=..., conversation_id=..., context=[ContextItem(...)])` with a prompt from `get_prompt(name, version).render(...)`. The gateway writes an immutable `llm_snapshots` row for every call, success or failure, in its own transaction: exact messages, template name and version, model, endpoint and params, context items (ids, prompt refs, scores), token counts, latency, and the output or error. A DB trigger rejects UPDATE; snapshots are deleted only with their conversation. Only `llm/` may use the HTTP client (`llm/client.py`), and prompts are never inline: `backend/tests/test_llm_boundaries.py` enforces both. Tests use `llm.testing.fake_gateway()`.
  - Prompt registry: `llm/prompts/<name>/v<N>.toml` (`${var}` placeholders, context in XML tags). A published version is never edited; add `v<N+1>`, evaluate, then move the caller's pinned version.

- **Telemetry:** `smriti_backend.telemetry`. Server code calls `get_telemetry().emit(Event(EventType..., user_id, ...))`; the web app posts to `POST /telemetry/events` (202). `emit` only appends to an in-memory buffer (full = dropped and counted, never waited for); a background thread computes edit distances (`rapidfuzz`) for `transcript_edited` / `summary_item_edited`, drops client events about conversations the user cannot access (rule 4), and bulk-writes `telemetry_events`. Never write telemetry synchronously in a request. Telemetry is not audit: audit stays synchronous and append-only. The worker, which has no request to protect, uses `telemetry.direct.DirectTelemetry` (each event in its own transaction, failures logged and dropped): the runner records `pipeline_stage_finished` for every job (stage, outcome `succeeded`/`retry`/`failed`/`lost`, attempt, duration, error type).
- **Agents and tools:** `smriti_backend.agent`. An agent acts only through `AgentSession` (`start`, `complete`, `call_tool(name, args, decided_by=<completion>)`, `finish`), which writes `agent_runs` / `agent_steps` in their own transactions: an `llm` step links to its call's snapshot, a `tool` step to the snapshot of the LLM call that chose it (tool, arguments, result size, duration, status, error). Tools are registered with `@tool(name, description, ArgsModel, RiskLevel.READ|WRITE|EXTERNAL)` in `agent/builtin_tools.py`; the args model's JSON schema is what the LLM sees and what calls are validated against. A handler gets only `ToolContext(db, user)` and **must enforce that user's permissions in its query** (`restrict_to_accessible`) and audit. `tool_settings.enabled` is checked on every call (`PATCH /admin/tools/{name}`: instant kill switch). Read tools run; write and external tools create a `tool_approvals` row and pause the run until `POST /approvals/{id}/decision` (approve, reject, or approve with edited `arguments`; only the user it acts for, or an admin), which runs it as that user if still enabled, appends a new step and emits `approval_decided` telemetry.
- **Operator console API** (`admin/console.py`, admins only, every read audited): `GET /admin/events`, `/admin/events/{id}`, `/admin/telemetry/stats`, `/admin/snapshots`, `/admin/snapshots/{id}`, `/admin/agent-runs`, `/admin/agent-runs/{id}` (with steps), `/admin/approvals`, `/admin/tools`, `PATCH /admin/tools/{name}`. **No meeting text by default** (`admin/redaction.py`): prompts, replies, before/after text, questions, tool arguments/results and non-metadata telemetry properties read `"[redacted]"`, errors show only their type, and rows carry lengths and `redacted`. A row is shown in full only with an active break-glass grant on its conversation (`Unsealer`, audited as `break_glass_read`); rows with no conversation stay redacted. An admin deciding someone else's tool approval gets the decision only. New admin endpoints that return content must go through `Unsealer`.
- **Maker-checker** (`governance/`, plan 13.1): `file_request(db, kind, payload, maker)` → pending `approval_requests` row; `decide(...)` by a different user applies the kind's registered handler (`register(kind, apply)`); the maker can never decide their own (`SelfApprovalError` → 403, audited as denied; DB CHECK `maker_is_not_checker`). API: `GET /admin/approval-requests`, `POST /admin/approval-requests/{id}/decision`. First kind: `break_glass`.
- **Notifications** (`notifications/`): in-app records per user (`GET /notifications`, `POST /notifications/{id}/read`, audited); delivery elsewhere comes later.

- **Context engine:** `smriti_backend.context`. One assembler (`Assembler.assemble(db, user, SessionInput, Switches)`) builds every prompt's context from three layers: **global** (`glossary_terms`, `people`: admin-managed via `/admin/glossary`, `/admin/people`; only entries whose name or alias the session mentions, matched across Devanagari and Roman with `textnorm`), **workspace** (`workspaces`, members, `pinned_notes`, `pinned_items`; the `context.documents.DocumentSource` hook is where the indexer plugs in), **session** (the question, the meeting, retrieved items given as references only). Budgets per layer (`CONTEXT_*_TOKENS`) are checked on the rendered text with the model's tokenizer (`LLM_TOKENIZER_PATH`, `make llm-tokenizer`; else a conservative estimate; `python -m smriti_backend.cli token-gap` compares both with real snapshot counts). A meeting over budget is shown at the most detailed level of its cached hierarchical summary that fits (`context.hierarchy`: chunk -> section -> meeting through the gateway, prompts `context.*_summary@1`, every point citing segments, cached in `context_summaries`). Output: XML-escaped blocks plus a manifest (ref, layer, source, id, tokens, cites); pass `context.context_items()` to the gateway, which stores it in the snapshot. Every layer filters by permissions in its query; `Switches` exclude layers, sources or ids. Summaries use it only with `CONTEXT_ENGINE_FOR_SUMMARIES=true` (`summary.extract@3`); off (default) the prompt is byte-identical to `summary.extract@2`.

## Recording flow

`POST /conversations` (with `meeting_type`: `online` needs `mic` + `system` tracks, `in_room` only `mic`) → `POST /conversations/{id}/tracks/{source}` once per track (multipart; each track is immutable, a re-upload is 409) → `POST /conversations/{id}/recording/complete`, which closes the recording and enqueues a `transcribe` job with `{"conversation_id": ...}`. Code: `smriti_backend.recordings`.

The worker's `transcribe` stage (`smriti_worker/transcribe.py`) runs ASR on each track through the `Transcriber` interface (`smriti_worker/asr.py`; today faster-whisper, configured by `ASR_*` env vars) and writes one immutable `raw_asr` **transcript version**: the full model output as JSON in Storage (`raw_output_key`) plus `transcript_segments` rows, each tagged with its track `source`. A track is not a speaker: `speaker_label` stays empty until diarization. Corrections must be new `transcripts` rows, never edits of the raw version. To re-transcribe (e.g. after an ASR fix), `python -m smriti_worker retranscribe <conversation id>` queues a `transcribe` job with `replaces` = the newest raw version: a new raw version is added next to it, and `diarize` always works on the newest raw version (one diarized version per raw version). Whisper writes at most 224 tokens per decoding window and Devanagari costs ~1 token per character, so windows are `ASR_CHUNK_LENGTH_SECONDS` (10 s) long; a window that still hits the limit is flagged `window_token_limit_reached` in the raw output, and U+FFFD from a split character is removed and counted (`replacement_chars_removed`). Dev runs on CPU (`large-v3-turbo`, `int8`); production is meant for an on-prem GPU (`large-v3`, `cuda`). Never run the pipeline on external cloud GPUs (rule 1).

On success `transcribe` enqueues `diarize` in the same transaction. The `diarize` stage (`smriti_worker/diarize.py`) runs the `Diarizer` interface (`smriti_worker/diarization.py`; today sherpa-onnx with pyannote segmentation-3.0 + WeSpeaker embeddings, local ONNX files from `make diarization-models`, `DIARIZATION_*` env vars) on each track and writes a `diarized` transcript version (`derived_from_id` = the raw one; turns JSON in Storage). Raw segments are split at speaker changes using the ASR word timings; every diarized segment keeps `source_segment_id` pointing at its raw segment. Labels are anonymous ("Speaker 1", ... by first appearance); tracks are diarized separately. Never turn a label into a name without evidence (rule 3). **Online meetings:** the mic track is the person recording and is labelled "Me" (not diarized); mic speech that is echo of the system track (speakers without headphones) is detected by `smriti_worker/echo.py` (log-energy envelope cross-correlation at the meeting's playback delay, `ECHO_*` env vars, threshold 0.8) and left out of the diarized version only; the diarization record in Storage lists every removed piece and `removed_ms`, the audit entry has `echo_removed_ms`, and the raw version keeps everything. In-room meetings: the mic is diarized like any track. Readers see the **current version** per conversation (`conversations/versions.py`, `TRANSCRIPT_PRECEDENCE`: diarized, else raw); segment and search queries must filter by it so lines never appear twice. `python -m smriti_worker backfill-diarize` enqueues missing ones.

On success `diarize` enqueues `summarize` in the same transaction. The `summarize` stage (`smriti_worker/summarize.py`) sends the **current version** to the LLM through the gateway (prompts `summary.extract` and `summary.merge`, pinned in `EXTRACT_PROMPT` / `MERGE_PROMPT`; `LLM_*` env vars) and writes one immutable `summaries` row per transcript version, with `summary_items` (`point` / `decision` / `commitment` / `action_item`) and `summary_citations` (segment ids). The LLM sees lines numbered `S1, S2, ...`, never UUIDs. Its reply is checked before anything is stored: an item without a citation to a real line is dropped, and an owner or due date not found in the cited lines (or, for an owner, not the cited speaker's label) becomes NULL, shown as "unknown". Long meetings are summarized in parts of `SUMMARY_CHUNK_CHARS`, then merged by a call that cites the parts' points. Each call's snapshot holds its prompt and reply; the summary's provenance record in Storage (`raw_output_key`) lists those snapshot ids, the `S<n>` → segment map, and what was dropped and why. `summaries.prompt_version` records the pinned templates (e.g. `summary.extract@2;summary.merge@2`; `summary-v1` was the pre-registry inline prompt). `GET /conversations/{id}/summary` returns the summary of the current version (or `null`); `python -m smriti_worker backfill-summarize` enqueues missing ones.

On success `diarize` also queues `index` (`search.reindex.request_reindex`, which skips if one is already waiting). The `index` stage (`smriti_backend.search.indexer`, run by `smriti_worker/index.py`) cuts the **current version** into speaker-turn chunks (`search.chunks`: one speaker on one track, cut at `SEARCH_CHUNK_MAX_SECONDS` but not below `SEARCH_CHUNK_MIN_SECONDS`), each with its segment ids, speaker display names (`speaker_names`, set by an editor with `PUT /conversations/{id}/speakers/{label}`, which re-indexes), track and meeting date; embeds them through `llm.embeddings.EmbeddingGateway` (bge-m3 on the server's Ollama, `EMBEDDING_*`; every batch is a snapshot); and **replaces** all the meeting's `search_chunks` in one transaction (nothing if a newer version appeared meanwhile). Call `request_reindex` from anything that changes chunks (a future transcript correction). `python -m smriti_worker backfill-index` queues missing ones.

**Search** (`smriti_backend.search.service`, `GET /search`, and the `search_transcripts` tool): keyword = Postgres full-text (`simple` config) over `search_text` (normalized words + `textnorm` cross-script keys) plus `pg_trgm` word similarity for typos, with the query expanded by every spelling of a glossary term or person it mentions; vector = pgvector cosine on HNSW (`SEARCH_VECTOR_MIN_SIMILARITY` drops unrelated neighbours); hybrid = reciprocal rank fusion (`SEARCH_RRF_K`). Filters: date range, speaker, person, workspace (live pins), conversation. **Permissions and filters are SQL conditions in both paths** (`_restrict`); never filter results afterwards. If embeddings are unreachable, hybrid falls back to keyword and says so.

**Questions** (`smriti_backend.qa`, `POST /questions` → 202, polled with `GET /questions/{id}`, `GET /questions`; only the asker sees a question): `POST` stores a `qa_questions` row and queues an `answer_question` job (payload `{"question_id"}`, atomically). The worker runs `QAAgent` as one traced agent run: **plan** (`qa.plan@1`: up to `QA_MAX_SEARCHES` queries and date ranges; the question as asked is always searched first) → **search** (each query a `search_transcripts` tool call with the asker's permissions, `decided_by` the plan; rankings fused into `QA_MAX_PASSAGES` chunks) → **context** (the assembler, with chunks as `Retrieved("search_chunk", id)`; optional `conversation_id` adds that meeting's transcript and scopes the searches; the user's `exclude_sources` switch off glossary / people / workspace_notes / pinned_meetings) → **answer** (`qa.answer@1`: claims citing block refs; a claim with no ref that rests on segments is dropped; no citable context = "unknown" without asking) → **verify** (`qa.verify@1`, a separate evaluator: each claim against its cited evidence only; only an explicit `true` keeps it). No surviving claim = status `unknown` (rule 3). The row stores claims (text, refs, segment ids, verdict), the context manifest (`sources`, with labels), the searches and every dropped claim with its reason. Reads re-check access: if the asker can no longer open a cited meeting (or the one asked about), the answer is `withheld`. An answer holds its meetings' text, so `qa_question_sources` links it to each cited meeting and a trigger deletes it when one is deleted. A job that failed for good reads as `failed`. Golden: the `answers` suite of `make eval` runs the real agent on `eval/golden/qa/` (answer rate, cites expected segments, citation precision, and `"answerable": false` questions must get "unknown").

## Non-negotiable rules

1. **On-premises only.** No calls to cloud AI APIs. The LLM is reached through an OpenAI-compatible endpoint configured by env var (Ollama in dev, vLLM in production).
2. **Immutable source data.** Original audio and raw ASR output are never modified. Corrections and normalized text are stored as separate versions.
3. **Cite everything.** Every AI-generated claim (summary point, decision, commitment, answer) must cite transcript segment IDs or document chunk IDs. If there is no evidence, say "unknown". Never invent owners, deadlines, decisions, or speaker identities.
4. **Access control before retrieval.** Enforce permissions in the database query before retrieval, never only after generation.
5. **Audit everything.** Every access, edit, export, and deletion is written to an audit log.
6. **No covert recording.** Recording state must always be visible to the user.
7. **No hard-coded config.** All model names, devices (`cuda`/`cpu`), and endpoints come from config/env.

## Product principles: harness, context, zero UI

Every future change must follow these.

### Harness engineering

- Every LLM call goes through one gateway module. It records a context snapshot: the exact assembled prompt, the prompt template name and version, the model, the retrieved chunks with IDs and scores, token counts, latency, and the output. Snapshots are immutable.
- Prompts live as versioned template files in a prompt registry, never as inline strings.
- Every agent tool is registered with a risk level: read, write, or external. Read tools run freely. Write and external tools pause for human approval (approve / reject / edit-then-approve). There is a global kill switch per tool.
- Generated output is checked by a separate evaluator step with its own prompt. A worker never grades its own work.
- Golden datasets in `/eval` are the regression gate. No prompt, model, or pipeline change ships if golden scores drop.
- Telemetry (edits, acceptances, copies, questions, overrides) is written asynchronously and must never slow down a user request.

### Context engineering

- One context assembler builds every prompt from three layers: global (org rules, glossary, people directory), workspace (team/project knowledge, pinned documents), and session (the current meeting or question).
- Each layer has a token budget. Content is ranked, deduplicated, and compressed (hierarchical summaries for long meetings) to fit it.
- Prompts use explicit XML tags for each context block, e.g. `<meeting_transcript>`, `<glossary>`, `<related_meetings>`.
- Users can switch context sources on and off. Every answer can show exactly which sources it used.

### Zero UI

- Employees should get value without opening the app: automatic processing, results delivered where they already work, questions answered from anywhere, proactive reminders.
- Zero UI never means covert. Recording always shows a visible indicator, and auto-start always gives a cancel window.
- Rich control screens (traces, snapshots, token budgets, prompt playground, evaluations) are for the internal operator console, not employees. The employee app shows only what builds trust: sources ("why"), confidence highlights, and inline editing.

## Auth, access control and audit (how every endpoint must work)

- **Authentication:** `smriti_backend.auth`. Identity providers (today `LocalPasswordProvider`: username + argon2id) only verify who someone is; `auth.service.issue_tokens` then issues Smriti's own tokens: a short-lived JWT access token and an opaque, rotated refresh token (stored hashed; reuse revokes all of that user's sessions). Add OIDC/SSO as another provider in `auth/providers/` that resolves to a `User` (`auth_provider="oidc"`, `external_subject=<sub>`), without changing endpoints.
- **Current user:** depend on `CurrentUser` (or `AdminUser`) from `auth.dependencies`. The user is reloaded on every request, so deactivation takes effect immediately.
- **Conversation access (rule 4):** every query on conversations or anything belonging to one (segments, summaries, embeddings, ...) **must** go through `access.query.restrict_to_accessible(stmt, user, <conversation_id column>, level)`. For `/conversations/{conversation_id}/...` routes use `ViewableConversation` / `OwnedConversation` or `require_conversation_access(level, action)` from `access.dependencies`. No access returns 404 (existence is not revealed).
- **Who sees what:** owners have full access; shared users get their grant's level (`conversation_access`, `viewer` < `editor` < `owner`). **Admins get no access to meeting content by default** (their rights are users, roles, tools, settings and the admin API). **Break-glass** (`access/break_glass.py`, `POST /admin/break-glass` with `conversation_id` and a written `reason`, `GET /admin/break-glass`, `POST /admin/break-glass/{id}/revoke`): one admin, one conversation, read-only, for `BREAK_GLASS_MINUTES` (default 120); with `BREAK_GLASS_REQUIRES_APPROVAL=true` the request (202) waits for a different admin's approval (maker-checker); whenever a grant starts, the meeting's owner gets a `break_glass_started` notification; checked against the database clock inside `accessible_conversation_ids`, so expired, revoked or demoted-admin grants stop working with no job. Every reader of conversation data calls `break_glass.audit_reads(...)` (the conversation routes via `require_conversation_access`, the list, search, the agent's search tool, Q&A), writing a `break_glass_read` audit entry with the grant id; new readers must too. All of this lives only in `access/query.py`.
- **Audit (rule 5):** call `audit.logger.record(...)` in every endpoint that reads, creates, edits, shares, exports or deletes, before `db.commit()`. Use `record_now(...)` for denials and failures that must survive a rolled-back request. `audit_log` is append-only (a DB trigger rejects UPDATE/DELETE). Never put passwords or tokens in `details`.
- **Sessions:** endpoints get a request-scoped session via `DbSession` and commit explicitly.

## Commands

`make dev` (Postgres + migrations + backend + worker + web, labelled logs, via `scripts/devrun.py`) · `make web` · `make web-test` · `make web-build` · `make up` (Postgres) · `make migrate` · `make backend` · `make worker` · `make create-admin` · `make test` · `make test-integration` · `make lint` · `make format` · `make health` · `make down` · `make eval` (every suite: transcription golden set: WER/CER with Devanagari↔Roman normalization, missed speech, DER, RTF; search: recall@k, MRR; answers: the Q&A agent with the real LLM; results in `eval/results/<suite>/<time>-<commit>.json`) · `make eval-draft CONVERSATION=<id> SAMPLE=<name>`.
Golden samples live in `eval/golden/asr/<sample>/` (`meta.json`, `audio/`, `reference_transcript.txt`, `reference_turns.tsv`; format in `eval/README.md`). Only `"reference_status": "verified"` samples are scored; drafts are the pipeline's own output. **Golden data is never committed**: `.gitignore` ignores all of `eval/golden/` except READMEs and `*.schema.json` (a test enforces it); it lives on Eko's server, synced with `make eval-sync` (`~/conversational_intelligence/eval-data`). Never copy real meeting text into tests, docs or reports: write synthetic examples.
Python is a uv workspace (root `pyproject.toml`; members `backend`, `worker`). Settings: `backend/src/smriti_backend/settings.py`. Integration tests are marked `@pytest.mark.integration` and only run with `--integration`; they use a throwaway `<POSTGRES_DB>_test` database.

## Web app (`/web`)

React 19 + TypeScript + Vite, no UI framework. Claymorphism design: all colours, radii and clay shadows are tokens in `web/src/styles/theme.css` (light + dark); never use a plain white background. API calls go through `web/src/api/` (`client.ts` keeps the access token in memory and the refresh token in sessionStorage, and refreshes once on 401). The dev server proxies `/api` to `SMRITI_API_URL`. Fonts (Nunito, plus Baloo 2 for Devanagari) and icons (lucide-react) are bundled: no CDN calls. Show only what the backend actually knows: pipeline stages not built yet appear as "coming soon", tracks are never presented as speaker identities (the one exception: the mic of an online meeting is "Me", set by the diarize stage), and summary items show their citations and "unknown" for missing owners/deadlines. Tests: Vitest + Testing Library (`make web-test`).

## Git workflow

- **One short-lived branch per feature**, cut from the latest `main` (`feat/<name>`, `fix/<name>`, `docs/<name>`). Never stack a feature branch on another unmerged one.
- **Merge to `main` as soon as its checks pass**: `make lint`, `make test-integration` (full Python suite, needs `make up`), `make web-test` and `make web-build`. If any fails, fix it on the branch; never merge red or skip a check.
- Merge with `git merge --no-ff` so each feature stays one visible merge commit, then delete the branch. Work never sits unmerged across features.
- Ship database changes with their migration in the same branch; check it goes up and down cleanly.
- At the end of every task, save its full report as `reports/YYYY-MM-DD-<feature>.md` (merged like any change), then push `main` to GitHub after the successful merge.

## Conventions

- Type hints everywhere.
- `pytest` for tests; every new feature ships with tests.
- `ruff` for lint and format.
- Small, focused modules.
- Keep `.env.example` up to date whenever a new config/env var is added.
