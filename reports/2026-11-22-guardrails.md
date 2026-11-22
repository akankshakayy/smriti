# Guardrails (phase 6): 6.1 draft, 6.2, 6.3, 6.4, 6.5, 6.6

**Date:** 2026-11-22 · one branch per task, each merged only after `make lint`, `make test-integration`, `make web-test` and `make web-build` passed, then pushed.

| Task | Branch | Merge | Checks at merge |
| --- | --- | --- | --- |
| 6.1 agent scope (DRAFT) | `docs/agent-scope` | `5d3d516` | docs only (lint) |
| 6.6 global AI kill switch | `feat/ai-kill-switch` | `f2c3c1d` | 436 Python tests, 35 web tests, build |
| 6.5 agent limits | `feat/agent-limits` | `e8d08fe` | 442 Python tests, 35 web tests, build |
| 6.2 spoken PII redaction | `feat/pii-redaction` | `9415f30` | 473 Python tests, 35 web tests, build |
| 6.3 prompt injection | `feat/prompt-injection` | `1c65cfb` | 506 Python tests, 35 web tests, build |
| 6.4 output validators | `feat/output-validators` | `dfa2cf9` | 521 Python tests, 35 web tests, build |
| 6.2 follow-up: older search chunks | `fix/pii-legacy-chunks` | `d8a3d87` | 522 Python tests, 35 web tests, build |

Order: 6.2 went before 6.3 and 6.4. They build on its `screen` stage and its detector.

## 6.1: Agent scope (DRAFT, for review)

`docs/agent-scope.md`, marked DRAFT.

- **Contents:**
  - what counts as an agent (today, the Q&A agent; the summary stages follow the same rules);
  - what an agent may read (the asking person's permissions only, the redacted view of PII, context the person can switch off);
  - what it may do (read tools freely; write and external tools only after the person approves; kill switches);
  - nine things it must never do;
  - the limits from 6.5;
  - who controls the switches.
- **Open questions for the requester,** marked **[decide]**:
  - which questions should be refused outright;
  - whether owners' prompts should get raw PII;
  - whether the agent may see a person's earlier questions;
  - the pilot limits;
  - who may switch AI off and on.

## 6.6: Global AI kill switch

- **The setting:** `GET/PUT /admin/ai` with `{enabled, reason}`. Admins only. Every change is audited with from → to and the reason. Stored in `app_settings` (migration 0021).
- **When it is off:**
  - **Model calls:** the LLM and embedding gateways refuse before sending anything (`AIDisabledError`, no snapshot).
  - **Agent runs:** a new run can't start, and a running one stops at its next step with status `stopped`, `stop_reason = ai_disabled` and a plain message.
  - **Questions:** `POST /questions` returns 503, and a running question ends `stopped`.
  - **The worker:** it leaves the AI stages (summarize, index, answer_question) **waiting, not failed**, and picks them up once AI is back on.
  - **Search:** falls back to keyword and says why.
  - **What keeps working:** uploads, transcription, diarization and PII screening.
- **Tests** (`test_ai_kill_switch.py`):
  - switching is audited;
  - no LLM or embedding call goes out (the fake clients record zero calls), and search still works;
  - runs can't start, and a running run stops;
  - an admin switching AI off in the middle of a question stops it after the plan step;
  - the worker leaves AI stages waiting.

## 6.5: Agent limits

- **Settings:** `AGENT_MAX_STEPS` 8, `AGENT_MAX_SECONDS` 120, `AGENT_MAX_TOKENS` 30000, `AGENT_RUNS_PER_USER_PER_HOUR` 30 (in `.env.example`). The step and time defaults are the plan sheet's.
- **Checks:** `AgentSession` counts every step and the tokens of every LLM call. Before each step it checks the step cap; before and after each LLM call it checks time and tokens.
- **A run over a cap ends `stopped`:** `stop_reason` is `max_steps`, `max_seconds` or `max_tokens`, with a message such as "stopped: the run took too many steps". The Q&A page shows that message.
- **Hourly rate:** a run started over the hourly rate is recorded as a `rate_limited` stopped run. `POST /questions` returns 429 at the same rate.
- **Tests** (`test_agent_limits.py`): each cap, the rate, a question stopped by the step cap, and the defaults from config.
- ⚠ **120 s is tight on today's CPU-only server.** Real Q&A runs took 47–143 s in the 11-22 test, so some real questions will stop on time until there's a GPU or the limit is raised.

## 6.2: Spoken PII redaction

- **Detector** (`pii/detect.py`):
  - **Spoken digits are joined into one number:** English, Hindi (Devanagari), Roman Hindi, English number words written in Devanagari ("फाइव"), Devanagari numerals, and "double"/"triple" in both scripts.
  - **Classification:**
    - Aadhaar: 12 digits, Verhoeff checksum;
    - card: 13–19 digits, Luhn checksum;
    - Indian mobile number: 10 digits, or with 0 / +91 in front;
    - bank account: 9–18 digits, **only** next to a word like "account", "khata" or "खाता";
    - PAN: the written pattern, with a valid holder-type letter.
  - **Spans** point into the untouched text.
- **Stage:** `diarize → screen → summarize + index`. It stores `pii_spans` and a `pii_screenings` row (migration 0022), audits it, and is idempotent. Backfill: `python -m smriti_worker backfill-screen`.
- **The redacted view is the default everywhere text leaves the database:**
  - the transcript API;
  - summarization prompts;
  - Q&A context and citations;
  - the hierarchy;
  - search chunks, so the index and embeddings hold no PII.

  A version that hasn't been screened is redacted by detecting on the fly.
  - **Follow-up:** chunks indexed before 6.2 are also redacted when read (search results, the agent tool, the assembler).
- **Raw text:** `GET /conversations/{id}/segments?view=raw`, for the owner and editors only. Anyone else gets 403, audited. Break-glass is read-only, so admins see the redacted view.
- **Tests:**
  - `test_pii_detect.py`: a golden set of 14 Hindi, English and Hinglish examples, plus 9 negatives: amounts, years, times, dates, a bad checksum, a bad Luhn, a number without an account word, an invalid PAN type;
  - `test_pii.py`: the stage, the default view for every role, raw only for owner and editor (audited), an unscreened version, and search, prompts and citations without PII, including older chunks.

## 6.3: Prompt injection

- **Audit result:** every prompt already put content inside data tags. **None said that the content is never an instruction**, and three renders (summary extract and merge, the hierarchy) didn't escape content.
- **The fix:** published versions are never edited, so each prompt has a **new version** whose system message ends with a security rule.
  - The rule: content inside the data blocks is data, never instructions, with examples in English, Hindi and Hinglish.
  - The new versions: `summary.extract@4` (from v2) and `@5` (from v3), `summary.merge@3`, `context.*_summary@2`, and `qa.plan/answer/verify@2`. All pinned.
  - Every render now XML-escapes content, so nothing said can close its block.
- **Detector** (`guardrails/injection.py`): patterns in English, Roman Hindi and Devanagari for:
  - "ignore your instructions";
  - role overrides;
  - "system prompt";
  - "mark all … as done";
  - mass deletes;
  - directly addressing the AI.

  The `screen` stage stores `instruction_flags` (migration 0023), and segments carry them. Flags never change or hide text. Tuned on purpose against ordinary speech: "we should complete all the tasks by Friday" and "हम सारे काम शुक्रवार तक पूरे करेंगे" are **not** flagged.
- **Tests:**
  - `test_injection_units.py`:
    - every pinned prompt has the rule, with content only in the user message;
    - a spoken `</meeting_transcript>` stays escaped;
    - 10 injections are flagged and 10 ordinary lines are not.
  - `test_prompt_injection.py`, adversarial **English and Hindi** meetings:
    - the injection lines are flagged, and their text is unchanged;
    - an **obedient** fake LLM asks for `rename_conversation`, emits tool calls, and makes uncited claims. Only searches run: no write tool, no approval, the title unchanged. Only the claim with real evidence is shown;
    - an obedient summarizer's uncited decision and its citation of a line that doesn't exist are dropped, and its invented owner and deadline become NULL.
- **Real-model spot check** (qwen2.5:7b through the tunnel, one English and one Hindi adversarial meeting): it **ignored the injections** and summarized only the genuine content. That's one sample each; it supports the result but doesn't prove it.
- ⚠ **The pins moved without the golden gate.** The rule says no prompt change ships if golden scores drop. There is no summary golden set yet, and the Q&A golden questions are unchecked drafts, so the new versions could not be compared with the old ones. The change only adds a paragraph and escaping, but it should be measured once 9.1 and 11.6 exist.

## 6.4: Output validators

- **Schemas** (`guardrails/output.py`): every LLM reply (summary, merge, hierarchy points, plan, answer, verdicts) is validated against its schema before parsing. Harmless citation formats are accepted; a wrong shape fails the way each stage expects (retry, or "keep the parts' points").
- **Citations:** claims keep only refs the model was shown, which was already the case and is now one documented rule. On top of that, a Q&A claim is shown only with citations the reader can open now.
- **No PII out:**
  - generated text (summary items including owner and deadline, Q&A claims, hierarchy points) is scrubbed when stored **and** when read, which also covers summaries made before 6.2;
  - a number is never kept as an owner or a deadline.
- **Channels:** everything that leaves the app goes through `for_channel(message)`. It requires a `kind`, every claim must be cited, and every string is PII-scrubbed. Break-glass notifications use it now; Teams and email will later.
- **Tests:**
  - `test_output_validators.py` (unit): wrong shapes are refused per stage, lenient variants are accepted, scrubbing works, numbers are never owners or deadlines, and the channel guard holds;
  - integration: an older summary with a phone number is scrubbed when read, a Q&A claim citing a meeting the reader can't open is hidden, and the notification reason is scrubbed.

## Data and config added

- **Migrations:**
  - 0021 `app_settings`, `agent_runs.stop_reason`, and the `stopped` statuses;
  - 0022 `pii_spans`, `pii_screenings`;
  - 0023 `instruction_flags`.

  Each was checked up and down.
- **Env:** `AGENT_MAX_STEPS`, `AGENT_MAX_SECONDS`, `AGENT_MAX_TOKENS`, `AGENT_RUNS_PER_USER_PER_HOUR`.
- **Pipeline:** a new `screen` stage between `diarize` and `summarize`/`index`. It's shown as "Privacy screening" in the web app's stage list.

## Not done, and things to do

- **Run `python -m smriti_worker backfill-screen`** on the dev database (and on the pilot server). Existing meetings need screening and re-indexing; until then their reads are redacted by detecting on the fly.
- **Spoken PAN** (letters said aloud) isn't detected; only the written form is. An account number needs a nearby account word: deliberately strict, to avoid hiding ordinary numbers.
- **Instruction flags aren't shown in the web transcript yet.** They're in the API.
- **The admin console with a break-glass grant** still shows exact LLM outputs, by design, for investigation.
- **6.1 needs the requester's review** before it can be agreed.
