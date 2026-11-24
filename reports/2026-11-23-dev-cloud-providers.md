# Development-only cloud providers: Claude CLI LLM and Sarvam speech-to-text

**Date:** 2026-11-23 · **Branches:** `docs/cloud-dev-rule`, `feat/llm-claude-cli`, `feat/asr-sarvam` (one merge each) · Checks: see "Checks" at the end.

## 1. Rule 1 (CLAUDE.md)

Rule 1 now has one exception. With `ENVIRONMENT=development`, a cloud provider (`LLM_PROVIDER=claude_cli`, `ASR_PROVIDER=sarvam`) may process only the recordings listed in `CLOUD_ALLOWED_RECORDINGS` (conversation ids you approve). Everything else is refused before anything is sent.

- Q&A across meetings only uses allowed meetings.
- Pilot and production stay fully on premises.
- Every LLM snapshot and every transcript version records its `provider`.

**Fail closed in three places:**

1. **Settings.** `ENVIRONMENT` defaults to `production`. A cloud provider in any other environment stops the backend and worker at start-up with a clear error.
2. **Guard.** The guard (`smriti_backend/cloud.py`) is checked before every send, against the database's view of which meeting each id belongs to.
3. **Audit.** Every refusal is audited as a denied `export` (`resource_type="cloud_provider"`, meeting ids only, never content). Every allowed send is audited as an `export` too: rule 5 says exports are audited, and sending a recording to a cloud service is one.

## 2. Claude CLI LLM provider (`LLM_PROVIDER=claude_cli`)

**What it runs** (`llm/claude_cli.py`). It calls the local Claude Code (2.1.330 here) once per gateway call. I checked the flags against the current headless docs and `claude --help`, and probed the real CLI once with a synthetic one-line prompt (no meeting data).

```
claude -p --output-format json --no-session-persistence
       --tools "" --disallowedTools "mcp__*" --strict-mcp-config --setting-sources ""
       --model $LLM_CLAUDE_MODEL --max-turns $LLM_CLAUDE_MAX_TURNS
       --system-prompt <template system message> --json-schema <template reply schema>
```

- **Prompt:** the template's user message, exactly as the registry rendered it, goes on stdin, so long meetings don't hit the command-line length limit.
- **Isolation:** no tools, MCP servers, settings or hooks. It runs in an empty temporary directory, so no CLAUDE.md is loaded.
- **No `--bare`:** that mode skips keychain/OAuth, so a Claude Code login would not work.
- **Reply schemas:** `llm/reply_schemas.py` maps every pinned template to the Pydantic model its output validator already checks. A test makes sure every template has one. The validators stay the real check.
- **Result:** `structured_output` becomes the reply text.
  - Tokens: prompt = input + cache creation + cache read; completion = output.
  - The snapshot's `model` is the exact model the CLI reports (`modelUsage`), e.g. `claude-haiku-5-5` when the alias was `haiku`.
  - With `--json-schema` the run takes 2 turns, so `LLM_CLAUDE_MAX_TURNS` is at least 2 (default 4).

**Same harness as today.** It goes through the same gateway, so snapshots (with `provider` and the schema in `params`), the global kill switch, agent limits, output validators and audit all apply. The guard runs after the kill switch and before anything is sent.

**Guard** (`gateway.CloudGuard`). Every meeting a call carries must be on the allow-list:

- its `conversation_id`;
- every meeting whose segments, chunks, summaries, action points or snapshots appear in its context items' ids or cites (`cloud.meetings_in`, one SQL union).

A call that carries no meeting content (e.g. `qa.plan`: the question only) may go. So **a gateway call carrying meeting content must name it** (written into CLAUDE.md); every current caller already does.

**Q&A across meetings.** With a cloud LLM, three things only see allowed meetings, all as SQL conditions:

- the `search_transcripts` tool (`Filters.only_conversations`);
- the `get_summary` tool;
- the Q&A context (`Switches.meetings`: pinned meetings, the asked-about meeting, retrieved items).

Anything that still slipped through would be refused by the guard.

**Errors are clear:**

| Case | Error | Retried? |
|---|---|---|
| Not logged in / invalid key (401, `authentication_error`) | `ClaudeNotLoggedInError`: says to run `claude` and /login or check `claude auth status` | no (a person must act) |
| Usage or rate limit (429, `rate_limit_error`, "usage limit") | `ClaudeUsageLimitError` | yes |
| Timeout (`LLM_CLAUDE_TIMEOUT_SECONDS`) | `ClaudeTimeoutError` | yes |
| Claude Code not installed | `LLMConfigError` naming `LLM_CLAUDE_COMMAND` | no |
| Max turns, no structured output, other failures | `LLMError` with the CLI's message | yes |

**Credentials.** `LLM_CLAUDE_AUTH=login` (default) removes `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` from the CLI's environment. My probe showed why: this machine's shell has an `ANTHROPIC_API_KEY` set, it overrides the Claude Code login, and the API rejects it with 401 `authentication_error`. With `login` the probe succeeded. `env` keeps the key.

**Badge.** `GET /settings/ui` returns `cloud_providers`. The sidebar shows "Claude (cloud) – dev only" (and "Sarvam (cloud) – dev only") whenever one is active. It is shown only in development.

**Operator console.** `/admin/snapshots` shows `provider` and can filter by it.

**Eval.** `make eval EVAL_ARGS="--llm-provider claude_cli"` (also on `answers`, `actions` and `golden-pack`) runs the LLM suites with that provider. Results record `provider` next to `model`. `ollama` stays the default.

**Migration 0032:** `llm_snapshots.provider`. Existing rows read `openai_compatible`; adding the column with a default fills them without an UPDATE, so the immutability trigger is untouched.

## 3. Sarvam speech-to-text (`ASR_PROVIDER=sarvam`)

**What it runs** (`smriti_worker/sarvam.py`): Saaras v4 (`saaras:v4`; Saarika and v2.5 are deprecated) through the **batch API**. The REST endpoint stops at 30 s; batch allows up to 2 h per file. One job per track:

1. create (`job_parameters`: model, mode, language, `with_timestamps: true`, `with_diarization: false`);
2. upload-files, which returns a presigned Azure URL; the audio is sent there with a `PUT` and `x-ms-blob-type: BlockBlob`;
3. start;
4. poll status every `SARVAM_POLL_SECONDS`, up to `SARVAM_JOB_TIMEOUT_SECONDS`;
5. download-files, then `GET` the result JSON.

**Settings and key.**
- `SARVAM_MODE=codemix` by default: English words in Roman script, Hindi in Devanagari, the closest match to how Hinglish is written.
- `SARVAM_API_KEY` comes from the git-ignored `.env` as a `SecretStr`. That is today's secrets setup; the status check lists a real secrets store as still open.
- The key goes only to api.sarvam.ai, never to the presigned storage URLs (tested).

**Guard.** `transcribe_conversation` checks rule 1 for the meeting before any audio is opened. A refusal is audited and fails the job for good. An allowed run audits the export and records `provider="sarvam"` on the transcript. Sarvam's full reply is kept unmodified in the raw output (`provider_output`, rule 2).

**Errors.**
- Retried: 5xx, 429, network errors, a job that runs too long.
- Permanent: 401/403 (key), rejected requests, a failed job or file.

**Migration 0033:** `transcripts.provider`. Existing raw versions are backfilled to `faster_whisper` (their model says so); diarized and corrected versions inherit their base's, now and in the backfill.

**Eval.** `make eval EVAL_ARGS="--asr-provider faster_whisper --asr-provider sarvam"`:
- scores both on the same golden samples (WER, CER, missed speech, DER, RTF; RTF includes upload and queueing);
- writes one results file per provider (`…-sarvam.json`) and prints the totals side by side;
- Sarvam only hears samples whose `drafted_from` meeting is in `CLOUD_ALLOWED_RECORDINGS`, in development. The others are listed as skipped.

### Does Sarvam return word-level timestamps and confidence? **No, neither.**

From Sarvam's docs (read 2026-11-23: the batch guide, the REST reference and the diarization how-to):

- **Timestamps are phrase-level only.** The batch guide says: "Word-level timestamps are not supported. The Batch API returns chunk-level timestamps only." The REST reference says the `timestamps.words` list holds "sentence or phrase segments, not individual words". (Some examples call it `chunks`; the client accepts both.)
- **No confidence of any kind** for the transcript. The only probability is `language_probability`, which is about language detection, and it appears only in REST responses.

**What happens today without them (no workaround built):**

- **Diarization alignment.** `split_by_speaker` splits a raw segment at speaker changes using its word timings. A Sarvam segment has none, so the whole phrase gets the speaker with the most overlap. Labels are correct per phrase, but a phrase that spans two speakers is attributed to one. On online meetings the mic/system split still separates "Me" from the others.
- **Confidence highlights.** No `segment_words` rows are written, so no words are underlined and the legend is hidden (it shows only when some line has confidence, `confidence_known`). Nothing tells the reader that this recognizer gives no confidence, so a clean-looking transcript is not a confident one.

**Changes that would be needed:**

1. **Word timings, option (a): local forced alignment (on premises).** Align Sarvam's text to the audio with a CTC aligner (e.g. a wav2vec2/MMS model that covers Hindi and English) and store the timings as derived word rows, the same pattern as `segment_words`. Diarization could then split phrases at speaker changes again. This adds a model and a step to the transcribe stage, and code-mixed text needs an aligner that covers both scripts.
2. **Word timings, option (b): Sarvam's own diarization.** `with_diarization=true` (beta) returns speaker-tagged entries. We would map those to our anonymous labels instead of running sherpa-onnx on Sarvam tracks. That means trusting a cloud diarizer and changing the diarize stage to accept external turns.
3. **Confidence.** Mark transcript versions whose recognizer gives no confidence (e.g. a `has_word_confidence` flag derived from the provider). The transcript view would then say "no word confidence from this recognizer" where the legend normally is. Real confidence would need a local re-scoring pass, e.g. a whisper or CTC forced-alignment posterior per word, which costs about as much as running whisper.
4. **Eval.** DER on Sarvam tracks reflects the phrase-level limitation. WER, CER and missed speech are comparable as they are.

## Tests (all with a mocked CLI and a mocked Sarvam API; nothing real is called)

- `backend/tests/test_claude_cli.py`:
  - the exact command, with the prompt on stdin and never on the command line;
  - the stale API key removed in `login` mode;
  - parsing of a real-shaped result: structured output, tokens, exact model;
  - notices printed before the JSON are skipped;
  - every error class; the retry semantics;
  - claude_cli refused outside development.
- `backend/tests/test_reply_schemas.py`: every pinned template has an object schema.
- `backend/tests/integration/test_cloud_llm.py`:
  - pilot is refused with nothing sent or stored and a denied audit;
  - a meeting not on the list is refused, whether named directly, through a context item, or as one id in a comma-joined chunk;
  - an allowed call stores `provider`, the exact model and the schema, and audits the export;
  - a call with no meeting content may go;
  - on-prem snapshots record their provider;
  - search, `get_summary` and the Q&A switches see only allowed meetings under a cloud LLM and everything on premises;
  - `/settings/ui` badge data.
- `worker/tests/test_sarvam.py`:
  - the full batch flow, call by call;
  - the key only on api.sarvam.ai;
  - upload headers;
  - phrase → segment mapping with no words;
  - the `chunks` spelling and a reply with no timestamps;
  - 403, 503, 429, failed job and failed file;
  - poll timeout; no key; refused outside development; badge.
- `worker/tests/test_transcribe_cloud.py`:
  - pilot, production and development-not-listed: no audio sent, no transcript, denied audit;
  - allowed: `provider="sarvam"`, Sarvam's reply in the raw output, export audited.
- `eval/tests/test_provider_compare.py`: Sarvam samples follow the allow-list; the comparison table.
- `web/src/components/CloudBadge.test.tsx`: the badge shows with `claude_cli` and nothing on premises.
- `test_llm_boundaries.py`: the Claude CLI client may only be used inside `llm/`.

## How to use it (development)

```
ENVIRONMENT=development
CLOUD_ALLOWED_RECORDINGS=<id>,<id>
LLM_PROVIDER=claude_cli        # and/or
ASR_PROVIDER=sarvam
SARVAM_API_KEY=...             # .env only
```

Then restart `make dev`. Before using `claude_cli`, check `claude auth status` (exit code 0 means logged in).

## Notes

- I ran the migrations against the dev database once by mistake, while your `make dev` worker was running the old code, and immediately rolled it back to 0031. No snapshot was written in that window, so nothing failed. `make dev` applies 0032 and 0033 on its next start.
- I have not called Sarvam for real (no key here), and I have not run the eval with either cloud provider: both need your approved recording ids. The first real Sarvam run will confirm the result shape (`words` vs `chunks`, and whether batch replies carry `language_probability`). The client accepts both spellings.
- The Claude CLI badge appears only when `ENVIRONMENT=development` and a cloud provider is set. If a cloud provider is set in any other environment, the app refuses to start.

## Checks

Each branch was merged only after the stop-on-failure script passed: `make lint`, `make test-integration`, `make web-test` and `make web-build`.

- `docs/cloud-dev-rule`: 632 Python tests.
- `feat/llm-claude-cli`: 655 Python tests, 95 web tests.
- `feat/asr-sarvam`: gated the same way before its merge, report included.

Migrations 0032 and 0033 go up, down to 0030 and up again cleanly, checked on a scratch database that was dropped afterwards.

**One false start.** The first gate run of the docs branch failed in three job-process timing tests (spawned processes timing out at 2 s). Your `make dev` worker was transcribing at the time, on about 3.5 cores of this laptop. I didn't stop it. I waited until the worker was idle, then reran every gate from the start. Nothing was merged red.
