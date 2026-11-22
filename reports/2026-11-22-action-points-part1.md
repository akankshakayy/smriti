# Housekeeping, and action points part 1 (10.1–10.5)

**Date:** 2026-11-22 · one branch per task; each merged only after `make lint`, `make test-integration`, `make web-test` and `make web-build` passed, then pushed. **One exception, below.**

| Task | Branch | Merge | Python tests at merge |
| --- | --- | --- | --- |
| Housekeeping: `AGENT_MAX_SECONDS=240` | `chore/agent-time-limit` | `2a6dfea` | ⚠ merged with 1 failing test, fixed in `8f4f1ad` |
| Fix: the limits test reads config | `fix/limits-test-config` | `8f4f1ad` | 522 passed |
| 10.1 deadline rule | `docs/deadline-rule` | `d3f48b3` | 522 passed |
| 10.2 data model | `feat/action-points-model` | `0c11ff7` | 529 passed |
| 10.3 extraction | `feat/action-extraction` | `ae108a6` | 567 passed |
| 10.4 speaker confirmation | `feat/speaker-confirmation` | `9df4a6d` | 571 passed |
| 10.5 deadlines | `feat/action-deadlines` | `144d44a` | 575 passed |

Web tests (35) and the web build passed at every merge.

## Housekeeping

- **`AGENT_MAX_SECONDS=240`** is now set in `.env` and `.env.example`, with the note "lower to 120 once a GPU exists". The code default stays at the plan's 120.
- **`backfill-screen` on the dev database:** **2 meetings screened** (the third has no transcript; its transcription failed earlier).
  - Both had **0 PII spans and 0 instruction flags**.
  - The screen jobs queued a re-index: 2 jobs, both succeeded, so the search chunks are rebuilt from the redacted view.
  - The queued summarize jobs ran too: 3, all succeeded; one wrote the missing summary of the re-transcribed meeting.
  - **How they ran:** the first attempt, from a script read on stdin, crashed because isolated job processes can't re-import such a script. The second, from a script file, succeeded.
- **⚠ Mistake, and its fix:** I merged and pushed `chore/agent-time-limit` with **one failing test**.
  - **What happened:** my command chain piped the test output through `grep`, so the chain carried on although the suite failed. The test hard-coded the 120 s default, while `.env` now says 240.
  - **The fix:** `fix/limits-test-config` (`8f4f1ad`), minutes later, with everything passing. The test now compares the limits with config and checks the code defaults separately.
  - **From then on:** merges go through a script that stops at the first failing check, and the merge runs only if it exits 0.

## 10.1: Deadline rule

CLAUDE.md rule 3 now says:
- Every action point cites segments.
- Owners and assignees are only people named in the cited text, or speakers whose names a person confirmed.
- Deadlines always show their source: stated (kept as said, with the quote and segments), set by Smriti, or manual.
- Smriti may set one only when it is labelled "set by Smriti", explained with a reason, and editable. It isn't binding until the person accepts or changes it.
- Only stated or accepted deadlines are binding, and only binding deadlines make anything overdue.

## 10.2: Data model

Migration 0024, module `smriti_backend.actions`.

- **`action_points`:** title, description, workspace, origin meeting, transcript version, evidence segment ids, status (open / in_progress / blocked / overdue / done / dropped), the snapshot that created it, created_by, and closed_by / at / reason.
- **`action_point_assignees`:** one row per person, each with its own status (pending / in_progress / blocked / done). A row links to a Smriti user and/or a people-directory entry, records the speaker label it rests on, and whether it's `confirmed`.
- **`action_point_deadlines`:** the full history, one `active` row at a time.
  - Fields: due date (may be empty for a vague stated deadline), `stated_as`, quote, source (stated / smriti_set / manual), reason, evidence, acceptance (binding / pending / accepted / changed), set_by, accepted_by / at.
- **`action_point_dependencies`** (blocked-by) and **`action_point_mentions`** (every meeting where it came up).
- **What the database refuses:**
  - a stated deadline without evidence;
  - a smriti_set deadline without a reason (empty or blank);
  - two active deadlines;
  - a self-dependency;
  - an AI-made action point without evidence (a person may create one without).
- **Status is derived:**
  - an explicit close stays;
  - all assignees done → done;
  - an active binding or accepted deadline in the past → overdue (dates in `LOCAL_TIMEZONE`, IST);
  - then blocked, in progress, open.

  The action point is **done only when every assignee is done, or someone closes it**.
- **Permissions** are SQL conditions: anyone who can see the origin meeting can see the action point, and assignees can always see their own (even without access to the meeting).
- **API, all audited:**
  - `GET /action-points` (by meeting, `mine`, status), `GET /action-points/{id}`;
  - `PATCH …/assignees/{id}`: your own assignment, or anyone's as an editor of the meeting;
  - `POST …/close`: editors only.

## 10.3: Extraction

- **The stage:** `extract_actions`, queued by `summarize` in the same transaction. Backfill: `backfill-actions`. It's an AI stage, so it pauses with the kill switch.
- **What the model sees:** the **redacted**, escaped lines, through the gateway, with the new prompt `actions.extract@1`. It carries the security rule and the meeting date, and is told never to turn deadlines into dates.
- **Checks in code:**
  - the reply's schema;
  - citations to real lines;
  - an assignee only if named in its cited lines, or as the label of a cited speaker; otherwise dropped;
  - a deadline only if it appears **word for word** in its cited lines. It's kept as said, with the quote, and **resolved to a date in IST by code** (`actions.dates`: weekdays, today / tomorrow / day after, this week / next week, month end, "in N days", explicit dates, in English, Hindi and Roman Hindi; anything vague stays without a date);
  - dependencies only between action points of the same reply.
- **Verification:** `actions.verify@1`, a separate evaluator, checks each proposal against its cited lines alone, and unsupported proposals are dropped.
- **The record:** `action_extractions` (migration 0025), one row per transcript version, keeps the LLM calls and every drop with its reason. It makes the stage idempotent.

## 10.4: Speaker confirmation

- **Who counts as confirmed:** a person **named in the cited text**; **"Me"** (the recorder of an online meeting, i.e. the meeting's owner); or a speaker whose label has a **name confirmed** in `speaker_names`.
  - A confirmed name is linked to a Smriti user or a people entry only when exactly one matches.
- **Everyone else** becomes "unconfirmed (Speaker 2)":
  - its status stays pending and can't be changed (409);
  - the owner gets a `confirm_speakers` notification, through the channel guard.
- **A name the LLM offers that isn't in the cited text is never used.**
- **Confirming later** with `PUT /conversations/{id}/speakers/{label}` fills those assignees in, audited, and the person then sees the action point as theirs.

## 10.5: Deadlines

- **Default deadline:** with none said, Smriti sets one `DEFAULT_DEADLINE_DAYS` after the meeting day. That's **7**, from config, and marked **[decide]** in `docs/agent-scope.md` (open question 6). It's labelled `smriti_set`, with a reason ("No deadline was said in the meeting. Set by Smriti: 7 days after the meeting …"), and acceptance `pending`.
- **A stated but dateless deadline** ("soon") is kept as stated, and no default is added.
- **Accepting and changing:** only confirmed assignees linked to a Smriti user can, both audited with from → to.
  - **Accept** (`POST …/deadline/accept`) makes it binding.
  - **Change** (`PUT …/deadline`) keeps the old row as `changed` and inactive, and adds a new `manual` row, accepted.
- **Overdue:** a pending Smriti deadline, even in the past, is never overdue. It becomes overdue once accepted.

## Tests

- **10.2** (`test_action_points.py`): every database refusal; per-assignee status (done only when all are done, blocked, an explicit close); the overdue rules; who sees and who changes what, including an assignee without access to the meeting; audit.
- **10.3:**
  - `test_action_dates.py`: 26 deadlines in three languages resolve correctly; 6 vague or impossible ones stay without a date.
  - `test_action_extraction.py`, with a fake LLM: cited, verified action points; the redacted, escaped prompt under the security rule; a name not in the line isn't used; a deadline not said is dropped; the dependency; every drop logged; idempotent; a wrong reply shape is retried; `summarize` queues the stage.
- **10.4** (`test_speaker_confirmation.py`): a guessed name is never used; "Me" → the owner; a pre-confirmed speaker is linked to the user; the owner is notified; an unconfirmed assignment can't move; confirming fills it in, and the person can then move it; no notification when everyone is confirmed.
- **10.5** (`test_action_deadlines.py`): the labelled pending default, only when none was said; a vague stated deadline gets no default; the days come from config; accept and change by assignees only, audited, with the history; overdue only once binding or accepted.

## Real-model run (qwen2.5:7b, the two recordings in the dev database)

| Meeting | Extract | Verify | Stored | Dropped |
| --- | --- | --- | --- | --- |
| E2E launch sync | 24 s, 729 prompt tokens | 6 s | **1 action point** | 0 |
| Website SEO and AI agents (excerpt) | 89 s, 3 090 prompt tokens | 14 s | **0** | 1 |

- **E2E launch sync:**
  - one action point;
  - one assignee, named in the cited line, so **confirmed**;
  - a **stated, binding** deadline, resolved to the Friday after the meeting, with the quote.

  It's what the recording says, and the verifier supported it.
- **SEO excerpt:**
  - **The miss:** the model returned **the worked example from the prompt itself** (its sample task, name and deadline) as if it were in the meeting, citing an unrelated line.
  - **The catch:** **the verifier rejected it** ("the evidence does not mention …"). It was dropped and logged, and nothing was stored. That's the separate evaluator doing its job.
  - **The fix to try:** `actions.extract@2` with neutral placeholders instead of realistic example values, evaluated on the 10.9 golden set.

## Not done, and next

- **10.6–10.10** (follow-up in related meetings, the overdue report, dependency alerts, the golden set, the board): not started, as instructed.
- **No web screens** for action points yet: API only.
- **Dependencies** are found only within one extraction, not across meetings (that's 10.6).
- **`workspace_id`** isn't filled in automatically yet.
- **Prompt changes:** neither `actions.extract@1` nor its example leak could be measured against a golden set, because none exists yet (10.9).
