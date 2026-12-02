# 10.17 Stop transcription, the Indic worker, the 1/12/26 meeting, speed (02-Dec)

Request: "Urgent, do only this, in order": (1) stop transcription, (2) a basic Indic
worker in batch mode, (3) the 1/12/26 meeting with it, (4) speed numbers. Tests,
plan and tracker, report, push, deploy. Decided during the work: normalization for
**every** provider, and the Indic worker as the **default** for new meetings
(both in the plan's Decisions tab).

**Status:** built, gate green, merged, deployed (r0014, then r0015 with the
allow-list change); the Indic worker runs on the R730 host. The 1/12/26 meeting is
transcribed with the Indic worker and has speakers, screening and search; **its
summary, action points and follow-up have not run yet** (Claude's usage limit, see
"The 1/12/26 meeting").

## 1. Stop transcription

- Job state `cancelled` (terminal, not a failure; `cancelled_by`). A running job's
  process is stopped within `JOB_CANCEL_CHECK_SECONDS` (2 s); the Indic worker hears
  it at its next heartbeat (≤ 15 s) and abandons the job before the next cut.
- `POST /conversations/{id}/pipeline/cancel`: the owner, or an admin of the meeting's
  organization (without reading anything). Editors get 403, others 404. Audited with
  every cancelled job. The meeting page has **Stop processing** while it runs.
- Everything already done is kept (earlier versions, finished stages). A stopped stage
  shows "… stopped", and **Start again** queues it; transcription can start again
  **with a chosen provider** (Indic worker, Whisper, Sarvam when allowed); an existing
  transcript is kept and a new raw version is made next to it.
- **Hard time limit per stage** (`JOB_STAGE_MAX_SECONDS`; deployed: transcribe 10 h,
  transcribe_indic 6 h, diarize 4 h, summarize 2 h, others 0.5–1 h): past it the stage
  is stopped and fails with `StageTimeLimitError` (no retry loop); remote jobs too.

## 2. The Indic worker (batch)

- **On the host:** Indic-Transcribe core, float32, revision `e083ab7dfeed` (pinned),
  as the user service `smriti-indic-worker` (no sudo, like Ollama), 16 threads,
  reusing the 4.13 model cache and package versions (transformers 4.57.6).
  `scripts/indic_worker_host.py` installs and runs it.
- **Over HTTPS with a service token:** only its SHA-256 is stored; it belongs to the
  operator organization (the licence allows Eko's own use only); it can claim that
  organization's remote jobs, fetch a job's audio while holding its lease, heartbeat,
  and send a result or failure. Nothing else. Revocable at once
  (`POST /admin/service-tokens/{id}/revoke`); unknown or revoked tokens get 401,
  audited; every claim, audio fetch, result and failure is audited.
- **Per job:** diarize each track (same models as the app), cut speaker turns (same
  speaker merged across gaps ≤ 1 s, 200 ms padding, ≤ 29.5 s including padding),
  transcribe every cut, one embedding per speaker (not the online mic, "Me"). The app
  compares the embeddings with the meeting's enrolled attendees **in memory** and
  keeps only the scores; embeddings are never stored (a test checks Storage and the
  database). The audio is deleted from the host when the job ends.
- **Provider `indic_worker`**, the deployed default (`indic_worker,faster_whisper`;
  Sarvam only when chosen). Whisper takes over when the worker is down
  (`fallback_reason: worker_down`, admins notified) or for another organization's
  meeting (`not_licensed`).
- **Normalization for every provider** (rule 2: raw unchanged): the diarized text goes
  through `transcript_normalize` (junk characters, glossary and people spellings of
  the organization, English words in Roman script); counts in the diarization record.

**Fixed after the first run:** the heartbeat ran on a thread, and the diarization
library holds Python's lock for minutes, so heartbeats stopped and the app took the
job back after its 2-minute lease (the first attempt of 1/12/26 was lost; nothing
was written). The heartbeat now runs in its own process
(`fix/indic-heartbeat-process`, merged); on the second attempt heartbeats arrived
every 15 s throughout. A stale audio copy that attempt left in the host's /tmp was
deleted.

## 3. The 1/12/26 meeting

- Found by the one-time start-up action (`OPS_RETRANSCRIBE`; the containers have no
  shell): **exactly 1 matching meeting** (title + owner Ankita Kumari). 0 jobs needed
  cancelling (the earlier Whisper run had already ended before the deploy). A new
  transcription was queued with `providers: ["indic_worker"]` and handed to the worker.
- Transcribed by the Indic worker; a new raw version (provider `indic_worker`), then
  speakers, screening and search ran.
- **Allowed for Claude** on your approval (Decisions tab, 02-Dec) and redeployed
  (r0015) without touching the running transcription.
- **Summary not made yet:** when it ran (13:26 IST) Claude's 5-hour usage limit was
  reached ("resets 9:30 UTC"), and its three attempts were used up within a minute.
  The limit has reset; the summary stage needs **Retry** on the meeting page (the owner
  or an editor). Action points and follow-up run after it. See "What is left".

## 4. Speed of the 1/12/26 meeting (numbers only)

| | |
|---|---|
| Audio length | 7,739 s (2 h 9 min), 1 track |
| Speech recognition (Indic-Transcribe core) | 2,494 s (41 min 34 s) |
| Real-time factor (recognition ÷ audio) | 0.32 |
| Worker run, claim to result (2nd attempt) | 65 min 21 s (diarization, download, embeddings: ~23 min 47 s together) |
| Peak memory (worker service) | 2.6 GiB |
| Threads | 16 |
| CPU time | 12.4 CPU-hours |
| Speaker turns found | 4 speakers; 1,274 segments |

Every later stage (IST, 02-Dec):

| Stage | Started | Took | Result |
|---|---|---|---|
| transcribe (hand to the Indic worker) | 12:14:44 | 3 s | delegated |
| transcribe_indic, attempt 1 | 12:14:55 | lost at 12:20 | heartbeat starved (fixed) |
| transcribe_indic, attempt 2 | 12:20:58 | 65 min 21 s | 1,274 segments |
| ingest_transcription (raw version) | 13:26:20 | 3 s | |
| diarize (worker's turns + normalization) | 13:26:23 | 8 s | 4 speakers |
| screen | 13:26:31 | 3 s | 0 personal numbers |
| identify_speakers (voice matching from scores) | 13:26:34 | 3 s | 0 of 4 suggested |
| index | 13:26:43 | 4 s | 489 search chunks |
| summarize | 13:26:37 | failed after 3 tries in 54 s | Claude usage limit |
| evaluate_summary, extract_actions, follow_up | (after summarize) | not run yet | |

The meeting's **Metrics** tab (owner) and **Admin → Performance** (per meeting) show
these from the database: the Speed card (audio, time to transcribe, recognition,
real-time factor, peak memory, threads, speakers / screening / summary / action points
times); the dashboard's speech-recognition section has peak memory, threads and the
later stages' averages per provider.

## Tests

- Runner: a job past its stage's limit is stopped and fails without a retry; per-stage
  limits; a cancelled job's process is stopped within seconds and stays cancelled.
- `test_indic_worker.py` (8): the whole path (delegation, `worker_down` before the
  worker is seen, claims only its organization's jobs, audio only with the lease,
  heartbeat, result with no embedding stored, raw version with provider, peak memory
  and threads, diarize from the worker's turns with the glossary spelling in the
  diarized text and the raw text untouched, a suggestion from stored scores without
  audio, the speed numbers); `not_licensed`; tokens (401s audited, revoke, stays
  revoked); cancel permissions and states; start again with a chosen provider;
  a cancelled remote job tells the worker to stop and refuses a late result;
  hand-over to Whisper while the worker is down; the remote time limit; the one-time
  action (0, 2, 1 match; never the title in its outcome; once).
- Host worker (5): cuts ≤ 29.5 s with padding, speakers per cut, embeddings (not for
  the online mic), stop within one cut, failure reported by type only, audio deleted,
  the heartbeat loop.
- Web: stopped stage with provider choice, Start again, Speed card, dashboard table.
- Migration 0043 up, down, up on a scratch database.
- Full gate: lint passed; 1,023 passed (Python), 152 passed (web), build OK.

## Deployment

- r0014 (12:10 IST): migrations 0041, 0042, 0043; also carried 22.1/22.2, 22.3 and
  10.16 (merged before, as you confirmed). Google sign-in for eko.co.in unchanged
  (checked: the start redirects to Google with `hd=eko.co.in`), health OK.
- r0015 (12:43 IST): the allow-list change; the running transcription carried on.
- The same two server items as before remain for IT (SSH reachable from the project
  network, no image scanner).

## Tracker (manual section 5 checklist)

- New row **10.17** (P0, under phase 10): In Progress until the summary runs; Start
  and Due 2026-12-02; Friday Win "Fri 2026-12-04: Meetings transcribed on premises
  with Indic-Transcribe, and stoppable"; Reviewer N/A.
- 22.1, 22.2, 22.3, 10.16: Done 2026-12-02 (merged and deployed), Blocker None.
- Decisions tab: the Claude approval for 1/12/26, and the 10.17 defaults.
- `make tracker-check` passed (238 rows).

## What is left

- **Retry the summary of 1/12/26** (owner or editor, the "Summary failed" card); then
  action points and follow-up run, and their timings go into this report.
- Not checked from here (needs a signed-in admin): that Eko's users and meetings look
  unchanged after the organizations migration, and that the Voice enrollment page
  lists the right people.
- Worth fixing next: a Claude usage-limit error should wait until the stated reset
  instead of using up the stage's attempts in a minute.
- The app's Claude token is the same subscription as other Claude use, so a long
  summary competes with it for the 5-hour limit.
