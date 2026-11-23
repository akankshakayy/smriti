# Action points part 2 (10.6–10.10), plus Fix A and Fix B

**Date:** 2026-11-23 · one branch per task, each merged only through the stop-on-failure check script (`make lint`, `make test-integration`, `make web-test`, `make web-build`), then pushed.

| Task | Branch | Merge | Python / web tests at merge |
| --- | --- | --- | --- |
| (owed) 12.8 report | `docs/report-web-recorder` | `1c30962` | 579 / 43 |
| Fix B: job errors keep the exception line | `fix/job-error-tail` | `6914d44` | 580 / 43 |
| Fix A: `actions.extract@2`; `{}` means none | `fix/actions-extract-v2` | `7308bb3` | 582 / 43 |
| 10.6 follow-up in related meetings | `feat/action-follow-up` | `1e465d2` | 586 / 43 |
| 10.7 overdue and accountability | `feat/action-accountability` | `aa466f5` | 590 / 43 |
| 10.8 dependency alerts | `feat/dependency-alerts` | `d23c3a1` | 593 / 43 |
| 10.9 golden set, runner, golden data pack | `feat/actions-golden` | `e8f744b` | 608 / 43 |
| 10.10 action board | `feat/action-board` | `d0eefa1` | 608 / 47 |

## Fix B: why the third dev meeting "failed"

- **The third meeting never failed transcription.** "Quarterly planning" (`fd1a2ae6…`) has **no audio tracks**, was never completed, and has **no jobs at all**. It's an empty conversation created on 29 Oct next to the SEO one, and there's nothing to transcribe.
- **The only failed transcription job** is the first attempt for "E2E launch sync" (`f408fce4…`), at 14:04 IST on 29 Oct.
  - **Cause:** it crashed in SQLAlchemy's table sorting during a write. That's the "worker never imported the `users` model" bug, **fixed 13 minutes later** (`76d677a`, 14:17 IST) with a regression test (`worker/tests/test_models_registered.py`).
  - **Since then:** the meeting's next job succeeded; the failed one stays as history.
- **A clear bug found on the way:** `jobs.last_error` kept the *first* 4 000 characters of a traceback, so the line naming the exception was cut off. That's why the cause wasn't visible in the database.
  - **Fixed:** `clip_error` now keeps the start and the end, with a test.

## Fix A: `actions.extract@2`

- **Placeholders:** the realistic worked example in v1 (a task, a name and "by Friday") is replaced by neutral placeholders (`<TASK>`, `<PERSON>`, `<DEADLINE PHRASE>`, `<S-REF>`), plus a line saying never to copy them. A test checks the prompt holds no realistic example.
- **⚠ Recorded exception to the golden-gate rule:** v2 was pinned without a golden comparison, because v1 has a known defect (the 7B model copied its example into a meeting that never said it) and no action-points golden set exists yet. Measure it once 10.9's set is verified.
- **A bug fixed with it:**
  - **What happened:** on the 20-second crash recording from the 12.8 test, the model replied `{}` three times; the schema check called that a wrong shape, and the job failed.
  - **Now:** `{}` means "no action points", with a test.
- **Real-model re-run** (qwen2.5:7b, dry run: proposed and verified, not stored):

| Meeting | v1 (2026-11-22) | v2 |
| --- | --- | --- |
| Website SEO and AI agents (excerpt) | copied the prompt's example; the verifier dropped it; 0 stored | **4 real proposals** from its own lines; the verifier kept 1 (a reading task the speaker committed to) and dropped 3 as unsupported |
| E2E launch sync | 1 correct (named assignee, "by Friday") | the same 1 correct action point |

## 10.6: Follow-up in related meetings

- **New stage `follow_up`** after `extract_actions` (queued in its transaction; `backfill-follow-up`; an AI stage).
- **Candidates:** open action points from *other* meetings that the meeting's owner may see (SQL permissions). One is considered when:
  - a confirmed assignee attended (the owner, or a confirmed speaker name);
  - its topic is found in this meeting (hybrid search limited to it); or
  - it belongs to a workspace this meeting is pinned in.

  At most `FOLLOW_UP_MAX_ACTION_POINTS` (8).
- **Proposals:** `actions.follow_up@1` (security rule, placeholders only) proposes:
  - status updates (done / in progress / blocked), each with an **exact quote**: one not found word for word in the cited lines is dropped;
  - mentions;
  - dependencies between these action points.
- **Verification:** `actions.follow_up_verify@1`, a separate evaluator, checks each proposal against its quote and lines alone.
- **What is stored:**
  - updates become **pending** `action_point_status_proposals` (proposed status, quote, segment ids, both snapshots);
  - mentions go to `action_point_mentions`;
  - verified cross-meeting dependencies are linked;
  - `action_follow_ups` keeps the candidates (with their reasons), the calls and every drop (idempotent).
- **Nothing changes status until a person decides:** `POST /action-points/proposals/{id}/decision` (`confirm` / `reject`), by the assignee it is about (or any confirmed assignee, if it's about the whole action point), or an editor of either meeting. Audited.

## 10.7: Overdue and accountability

- **The daily job:** the worker queues `mark_overdue` once per IST day (also `python -m smriti_worker mark-overdue`). It stores derived statuses; **only binding (stated) or accepted deadlines** count.
- **`GET /accountability/action-points/{id}`** and **`GET /accountability/people/{user_id}`:** facts built by code (no LLM), each with links to its sources (meeting and segment ids). For example:
  - "Status: overdue. Raised in “Planning”."
  - "Due 20 Nov (stated in the meeting as “by Friday”)."
  - "The binding deadline passed 3 days ago."
  - "Discussed in 1 meeting since: “Review”."
  - "1 proposed update waiting for confirmation."
  - "No completion evidence yet."
- **A Smriti deadline nobody accepted** is described as "not yet accepted, so not binding".
- **No blame or judgement:** a test checks the wording against a list of blaming words. A person's view only shows action points the caller may see.

## 10.8: Dependency alerts

- **When:** a blocking action point becomes **done or overdue**. This covers an assignee update, a confirmed proposal, an explicit close and the daily check.
- **Who:** the confirmed, user-linked assignees of each dependent action point get a `dependency_update` notification.
- **How:** through the channel guard (no PII; a test checks a phone number is redacted), once per blocker, dependent, person and event.

## 10.9: Golden set and golden data pack

- **Format** (tracked: schemas and README only; data ignored by git):
  - `eval/golden/actions/meetings/<id>.json`: expected action points with title, assignees, deadline phrase, `blocked_by` and cited segments;
  - `eval/golden/actions/followups/<id>.json`: "meeting B should confirm action point X of meeting A" (done / in progress / blocked / none).
- **Runner:** `make eval` (suite `actions`) runs the real extraction and follow-up as dry runs (nothing stored). It reports:
  - extraction **precision and recall** (one-to-one matching by shared cited segment or at least 50% title-word overlap);
  - **assignee accuracy** (names compared across scripts);
  - **deadline accuracy**;
  - **follow-up accuracy**.

  Results go to `eval/results/actions/`. Today there are no verified files, so it reports "skipped".
- **Golden data pack:** list conversation ids in **`eval/golden/selected.txt`** (a template with comments is there, and git ignores it), then run **`make golden-pack`**. Each meeting gets `eval/golden/pack/<id>/`:
  - `transcript/`: an ASR golden sample draft (audio, `reference_transcript.txt`, `reference_turns.tsv`);
  - `summary.json`: every item with its cited lines;
  - `action_points.json`: in the golden format;
  - `questions/q1…q6.json`: **5 the meeting answers, 1 it doesn't**, drafted by the new `golden.questions@1`, with segment ids;
  - `segments.tsv`;
  - a **README saying exactly what to correct** and where each corrected file goes.

  Existing folders are never overwritten.
- **Real-model demo** on the two dev meetings, written to the scratchpad, not to `eval/golden/pack/`: both packs complete, with 5 answerable questions citing real segments plus 1 unanswerable each. **Your step:** put the meeting ids you choose in `selected.txt` and run `make golden-pack`.

## 10.10: Action board

- **Where:** a new web page **"Action points"** (`/actions`, in the nav).
- **Views:** Mine (the default), All I can see, By meeting, plus status filters (including overdue).
- **Each card shows:**
  - the task, with a link to **the cited moment** in the recording;
  - the status (**overdue in red**);
  - each assignee with their own status: yours is a select you can change, and unconfirmed speakers are marked "name not confirmed";
  - the deadline labelled by its source: "Stated: “by Friday” · 23 Oct", "Set by Smriti – please accept · …", "Set by Smriti · accepted by X", "Changed by X · …";
  - for your deadlines, **Accept** and **Change** (date);
  - **pending proposals** with the quote and a link to where it was said, with **Confirm** and **Reject**;
  - what it waits on.
- **API additions:** meeting titles, and the names of whoever changed or accepted a deadline.

## Tests added

- **Fix B:** shortening keeps the exception line.
- **Fix A:** the empty reply; the placeholder-only prompt.
- **10.6** (`test_action_follow_up.py`, fake LLM):
  - proposals are pending, and statuses don't change;
  - mentions and the cross-meeting dependency are stored;
  - another user's action point is never considered;
  - drops are logged (inexact quote; unsupported by the verifier);
  - idempotent;
  - the assignee confirms; non-deciders get 403/404; the editor rejects; re-deciding is 409.
- **10.7** (`test_action_accountability.py`):
  - overdue only for binding or accepted deadlines, and closed ones untouched;
  - queued once per day;
  - facts with sources, and no blaming words;
  - the person view respects permissions.
- **10.8** (`test_dependency_alerts.py`): done, overdue and explicit close alert the dependents' assignees, once, with PII redacted; unconfirmed assignees without a user get nothing.
- **10.9:**
  - `test_actions_eval.py`: matching, scoring, loaders, a run;
  - `test_golden_pack.py`: selected-list parsing, a full pack with mapped questions and README, never overwrites;
  - the ignore-rule test covers the new paths.
- **10.10** (`ActionBoardPage.test.tsx`): deadline labels, overdue red, cited-moment links, filters, your own status update, accept, confirm proposal, change deadline.
- **The injection test** now also covers `actions.follow_up@1`, `actions.follow_up_verify@1` and `golden.questions@1`.

## Not done, and notes

- **Real-model follow-up:** follow-up wasn't run on real meetings. The two dev meetings aren't related, and its quality needs the 10.9 follow-up cases.
- **`selected.txt` is empty:** no golden pack has been written into `eval/golden/pack/` until you list the meetings.
- **No board screen yet** for the accountability views or notifications. They're API only; the board links to the recording.
- **Proposals can't be bulk-confirmed**, and there's no reminder for proposals left pending.
- **Dev environment:** the backend (port 8010), web (5180) and worker started for the 12.8 test were stopped at the end of this task.
