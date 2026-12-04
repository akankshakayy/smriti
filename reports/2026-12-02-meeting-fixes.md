# 10.18–10.21 Fixes from the 1/12/26 meeting (02-Dec)

Request: "Fix issues found on the 1/12/26 meeting. Do only this, one short branch each."
Numbers only in this report: no meeting content. Everything on premises except the
LLM steps already allowed for Claude.

**Tracker as you go:** the rule is now in CLAUDE.md's task tracker section, and each
step's plan/tracker update went in with its code (new rows 10.18–10.21 under phase 10,
each marked In Progress when started and Done when its branch was merged).

| Item | Branch | Release |
|---|---|---|
| 1. English outputs (10.18) | `feat/english-outputs` | r0016 |
| 2. Claude usage limit (10.19) | `feat/usage-limit-wait` | r0017 |
| 3. Speakers (10.20) | `feat/speakers-count-reidentify-split` | r0018 |
| 4. Faint voices (10.21) | `feat/faint-voices` | merged 02-Dec (630ec5b), in every release since |

## 1. English outputs (10.18)

- Summaries and action points are written in English whatever the transcript's
  language: new prompt versions `summary.extract@6` (and `@7` for the context-engine
  path), `summary.merge@4`, `actions.extract@3` ("translate what was said, never copy
  Hindi or Hinglish sentences; people's names in English letters, transliterating
  names said in Devanagari"). Deadlines stay in the speaker's words; evidence quotes
  and citations are unchanged. Transcripts stay as Indic-Transcribe core writes them.
- The checkers judge English items against Hindi/Hinglish evidence:
  `summary.evaluate@2`, `actions.verify@2` ("a faithful translation, or a name
  written in English letters, is not a change").
- Owners and assignees written in English letters are matched to the cited lines
  across scripts (the summary's owner check now uses the same cross-script matcher as
  action points).
- **English is the organization default**: a new organization setting (Organization
  page, "Summaries and action points: Language", English by default, audited); a
  meeting owner's own preference can still choose another language for summaries;
  action points follow the organization's language.
- No realistic example name in the new prompts (the 7B model once copied one).

## 2. Claude usage limit (10.19)

- Claude's usage-limit message states the reset ("resets 9:30am (UTC)"); it is read
  into a time (+1 minute), and the stage **waits until then without using an
  attempt** (job pending, `run_after` = reset). The meeting page shows
  "Summary: waiting for AI usage limit to reset (until HH:MM)"; nothing to press.
- `OPS_RUN_STAGES`, a one-time start-up action like `OPS_RETRANSCRIBE`, queues failed
  or cancelled stages of one meeting by id (used for 1/12/26: no login or shell is
  available here).

## 3. Speakers (10.20)

- **Number of speakers** on the meeting (speaker panel, editors, audited), else the
  attendee count (2+), is a **target, not a cap** for diarization: clustered by
  similarity first, and only if fewer voices are found, clustered again into the
  target; more voices are kept. Online meetings: the system track targets one fewer
  ("Me"). Used by the app and by the Indic worker.
- **Re-identify speakers** (owners and editors): diarizes the finished meeting again
  into exactly N speakers, without re-transcribing, as a new version; names
  confirmed for the old speakers are cleared (they would point at other voices),
  audited; voice matching, screening and the later stages run again. 409 while
  transcription or labelling runs.
- **Split speaker** in the speaker editor: tick lines of a speaker, they become one
  new speaker (at least one line stays); recorded as a move edit.

## 4. Faint voices (10.21)

**(a) Recorder settings.** Before: the web recorder asked for `audio: true`, so the
browser defaults applied: **noise suppression on, echo cancellation on, auto gain
on**. Now (in-room, which is all the web recorder records): **noise suppression off,
echo cancellation off, auto gain on**. The desktop recorder does not exist in the
repository yet (`/desktop` is empty), so there is nothing to change there; the
same settings apply when it is built.

**(b) Per-turn loudness.** The Indic worker brings each speaker turn up to −20 dBFS
before transcribing it (at most +20 dB, never past 0.95 of full scale; louder turns
untouched); the result counts the turns it boosted.

**(c) DeepFilterNet trial.** TRIAL_RESULTS

**(d) Low-audio flags.** Each line's level (dBFS, ignoring pauses) is measured from
the audio (`measure_levels`, after speaker labelling; derived table, raw rows
untouched); lines quieter than −40 dBFS show "low audio, please check" in the
transcript view. 1/12/26: LEVELS_1226

## 5. The 1/12/26 meeting

Summary, action points and follow-up ran after items 1 and 2 were deployed (English
prompts), queued by `OPS_RUN_STAGES` (IST, 02-Dec):

| Stage | Started | Took | Numbers |
|---|---|---|---|
| summarize | 16:05:42 | 1 min 57 s | 56 items kept, 3 dropped (no valid citation) |
| evaluate_summary | 16:07:39 | 42 s | pass rate 0.41: 23 supported, 22 partial (shown with "check this"), 11 unsupported (hidden) |
| extract_actions (with the verifier) | 16:08:21 | 1 min 14 s | 13 action points kept, 10 dropped |
| follow_up | 16:09:35 | 3 s | 0 earlier action points to check |

Earlier stages (from the first report): transcription by the Indic worker
65 min 21 s for 7,739 s of audio (recognition 2,494 s, real-time factor 0.32), speaker
labelling 8 s (4 speakers, 1,274 lines), screening 3 s, voice matching 3 s.

**Re-identify:** waiting for the real number of speakers from you (before/after to
follow).

## Tests

- 10.18: the pinned prompts ask for English and names in English letters, deadlines
  as said; the checkers accept faithful translations; an owner in English letters
  matches the name said in Devanagari; organization language set, audited, the
  owner's preference still wins; tests pinned to old prompt versions updated.
- 10.19: reading reset times (UTC, another time zone, a date, already past today,
  none); the error carries it even when wrapped; a job at the limit waits without
  using an attempt; the status says until when; the meeting page card.
- 10.20: the target (raised to it, never capped, exact for Re-identify, back to the
  threshold after), the online system track, Re-identify makes a new version once and
  clears names, API permissions and conflicts, Split.
- 10.21: recorder constraints; loudness (target, gain limit, peak limit, loud left
  alone, pauses ignored); levels measured once and flagged in the API and the view;
  the trial's measures; trial results are numbers only and never ingested.
- Gates: every branch passed lint, the full Python suite (last: 1,049 passed), web
  tests (156) and the build. Migrations 0044, 0045, 0046 each up, down, up.

## Tracker (manual section 5 checklist)

- New rows 10.18–10.21 (P0, phase 10), each with Start 2026-12-02, Friday Win
  "Fri 2026-12-04: …", Reviewer N/A. 10.18–10.20 Done 2026-12-02. 10.21 In Progress: the DeepFilterNet trial on the 20 golden calls is done (not adopted: agreement with Sarvam 0.541 vs 0.592 without it); the 1/12/26 trial reruns after the evaluate-mode fix (`fix/indic-evaluate`, 03-Dec). That is its blocker.
- `make tracker-check` passed (242 rows).

## What is left

- Your real number of speakers for 1/12/26, then Re-identify and before/after numbers.
- 10.21: rerun the enhancement trial on 1/12/26, then close the task (DeepFilterNet stays off unless it helps there).
