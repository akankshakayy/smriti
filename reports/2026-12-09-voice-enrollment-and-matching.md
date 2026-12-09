# 10.40 / 10.41 / 10.42 Voice enrollment bug, voice matching check, 1/12/26 speakers

Date: 2026-12-09 · Branches: `fix/voice-enroll-long`, `fix/diarization-model-pin` ·
Release: **r0040** (`e782125`), live 2026-12-09 13:33 IST · Numbers only.

## 1. Long voice recordings (10.41)

**Reproduction.** Real Chromium (desktop, and Android emulation as a Pixel 7) with a
fake microphone playing speech, recording 35, 78, 120 and 130 s. Before the fix the
page recorded one WebM; the server decoded all of it (35.0 / 78.0 / 120.0 s of audio;
32.0 / 70.3 / 109.7 s of speech). **The split into ~25 s parts did not reproduce** in
Chromium. Safari on iPhone and real Android phones are not available on this machine
(no WebKit build); they were not tested.

**What the server saw** (`voice_enrollment_events`, Eko, since enrollment went live on
2026-12-02): 20 enrollments, 19 accepted, **1 failed as too short** (29.7 s of speech in
a 672 KB WebM upload, about 43 s of recording). That person recorded again and was
accepted. 17 people tried; 17 have an accepted voiceprint; **0 never got one**; 0 deleted.
So the 78 s recordings colleagues describe never reached the server as failures. The
likely cause is the page itself: "Use this recording" stays disabled with "At least 30
seconds of speech are needed" until the browser's own speech meter counts 30 s, and that
meter (a level threshold, not the server's voice detector) can undercount on phones with
automatic gain. Not changed in this task (see "Open").

**Fix (as asked).**
- The recorder hands over a chunk every second; `web/src/lib/recording.ts` decodes all
  chunks and joins them into **one 16 kHz mono WAV** before preview and upload. If a
  browser hands over pieces that are files of their own, each is decoded and joined in
  order. Longer than `VOICE_ENROLL_MAX_SECONDS` (120): trimmed, never split.
- The timer shows m:ss "(up to 2:00)"; the preview says "Your recording: 1:18" (WAV
  states its length, so the player shows it too) and "(trimmed to the first 2:00)".
- The worker measures speech across the whole recording (as before) and now keeps
  `recording_seconds` and `used_seconds` in `quality_metrics`.
- Checked in real Chromium after the fix (one-second chunks):

  | Recorded | Chunks | WAV length | Speech (server) | Trimmed |
  |---|---|---|---|---|
  | 35 s | 35 | 35.0 s | 32.1 s | no |
  | 78 s | 77 | 78.0 s | 68.9 s | no |
  | 120 s | 118 | 119.9 s | 108.5 s | no |
  | 130 s | 128 | 120.0 s | 109.8 s | yes |
  | Android emulation 35 / 78 / 120 s | 35 / 77 / 118 | 34.9 / 78.0 / 119.9 s | 32.0 / 69.6 / 108.5 s | no |

- Tests: `recording.test.ts` (35, 78, 120 s of one-second chunks; 78 s as four separate
  files 25+25+25+3; 150 s trimmed to 120; nothing decodable), `VoicePage.test.tsx`
  (35 / 78 / 120 / 150 s: one POST, one `audio/wav`, full length shown),
  `test_speaker_id.py` (35 / 78 / 120 / 150 s: one enrollment, measured whole, trimmed).

## 2. Affected people and the notice (10.41)

| | Number |
|---|---|
| Enrollments failed as too short since 2026-12-02 | **1** |
| People with a too-short failure | 1 (accepted later) |
| People who never got an accepted voiceprint | **0** |
| Notifications sent | **0** (nobody qualifies) |

The one-time notice ran at r0040's start (audited, once). Rule: active people who tried,
never got an accepted voiceprint, have none now and never deleted one. Nobody matched.
If colleagues were blocked in the browser (above), they never reached the server and are
not in these numbers. A notice to them would need a different list (for example, everyone
without a voiceprint).

## 3. Is voice matching working (Eko), before and after 10.40

10.40 ran at r0040's start: `identify_speakers` with the current rules for every Eko
meeting since 2026-12-02 that has a diarized transcript (13 of 18; 5 have none). All 13
jobs succeeded.

| | Before | After 10.40 |
|---|---|---|
| People enrolled (accepted voiceprint) | 17 | 17 |
| Meetings since 2 Dec | 18 | 18 |
| Meetings with matching run | 9 | 13 |
| Speakers looked at (newest run per meeting) | 9 | 32 |
| Suggestions made | 0 | **2** |
| Unknown: could be A or B (ambiguous) | 7 | **19** |
| Unknown: not enough clean speech | 2 | 11 |
| Unknown: not enrolled / too faint / mixed voices | 0 | 0 |
| Median clean speech per speaker | 230.8 s | 69.2 s |
| Suggestions confirmed / rejected (all runs) | 0 / 0 | 0 / 0 |
| Pending suggestions | 15 (older rules) | 2 (older ones superseded) |
| Compared with | whole organization: 9 | whole organization: 32 |
| Threshold (no calibration yet) | 0.50; 0.65 without attendees; margin 0.10; 10 s clean speech | same |

**Reading it.** Matching runs, but it rarely names anyone, for two reasons:
- **No meeting since 2 Dec has attendees entered.** Every speaker is compared with all
  17 enrolled people at the stricter no-attendees bar (0.65). With 17 candidates the best
  two are often within 0.10 of each other, so "could be A or B" (19 of 32).
- **Nobody has confirmed or rejected a suggestion**, so the weekly recalibration has
  nothing to learn from (it needs settled speakers) and the threshold stays at the
  defaults.

## 4. How to test it properly

1. **Before:** 3–4 colleagues with an accepted voiceprint (My voice shows "Accepted").
   Each re-records once on this release if their first recording was very short.
2. **Start the recording with attendees entered:** pick the 3–4 people in the attendee
   chips (and set "Number of speakers" if guests join). This is the step that was missing
   in every meeting so far: it limits matching to them, at the 0.50 bar.
3. **Run a 20-minute meeting** in one room on one laptop or phone, each person talking
   for at least a minute in total, ideally not over each other. Speakers need at least
   10 s of clean speech (no overlap, not faint, not unclear) to be matched.
4. **Afterwards, in Speakers:** accept each correct suggestion, reject each wrong one,
   and name the unknown ones. Every decision is recorded and counted. Confirmations also
   refine the voiceprint and feed the weekly recalibration.
5. **Then read the numbers:** Admin › Performance (suggestion accuracy) and the next
   start-up `VOICE MATCHING REPORT` line. Repeat with 2–3 meetings to get a trend.

## 5. 1/12/26 speakers (10.42)

| | Before | After |
|---|---|---|
| Meetings titled "1/12/26" (Eko) | 1 | 1 |
| Speakers in the current transcript (diarized) | 4 | 4 |
| Lines per speaker | 842 / 352 / 71 / 9 | unchanged |
| Saved speaker count on that meeting | **none** (no `expected_speakers`, no audit entry for one) | none |
| Re-identify since a count was saved | no | no |
| Voice matching runs on it | 0 (created 1 Dec, before the 10.40 window) | 0 |

**The count of 19 is not saved on this meeting**, so Re-identify was **not run**: it only
uses a saved count, and I did not assume one. Either the count was set on another meeting
or the save did not go through. Clean speech seconds per speaker come from a matching run,
and there has been none on this meeting, so they are not available yet.

**Speaker count is a target, never a cap (checked in the code).** Every place a count
reaches clustering:
- `worker/smriti_worker/diarization.py` `SherpaOnnxDiarizer.diarize`: clustered by
  threshold first; re-clustered into the count only when **fewer** voices were found; more
  are kept. Used by the app's diarize stage and the Indic worker's batch path
  (`indic_worker._turns_of`).
- `worker/smriti_worker/live.py` `cluster_pieces` (live transcription): agglomerates to
  the target only when fewer clusters were found.
- `diarize.track_target`: an online meeting's system track targets one fewer ("Me").
- **Fixed in this task:** Re-identify speakers diarized into **exactly** N
  (`exact=True`), a cap, although the speaker editor said "A target, not a limit". It now
  uses the count as a target like everything else (`exact` removed; tests updated). The
  waiting message reads "Re-identifying speakers (target N)".

## Deployment

- r0038 and r0039 failed at the image build: the WeSpeaker speaker-embedding model was
  re-uploaded on GitHub under the same URL, with 39 bytes appended (one ONNX metadata
  entry, `feature_normalize_type = global-mean`; weights byte-identical). sherpa-onnx reads
  that key, and every voiceprint was made without it, so the download now accepts that
  known re-upload only by cutting it back to exactly the pinned file (checked by sha256);
  anything else still stops the build (`fix/diarization-model-pin`, tests).
- r0040 deployed and verified (16 checks: 14 pass, 2 not applicable).
- Start-up actions (each once, audited): `OPS_VOICE_RERECORD_NOTICE`,
  `OPS_RERUN_VOICE_MATCHING_SINCE=2026-12-02`, `OPS_REIDENTIFY_MEETING=1/12/26`
  (`eko-deploy.toml`), code in `backend/src/smriti_backend/ops/voice_check.py`.

## Checks

`make lint`, `make test-integration` (1213 passed, 8 skipped), `make web-test`
(210 passed), `make web-build`: all green on both branches. Tracker: `make tracker-check`
passed (manual section 5 checklist: project name, priority, status, dates by status,
Friday Win, named blocker, reviewer N/A).

## Open (needs you)

1. **1/12/26:** which meeting has the count of 19? Or set it again on 1/12/26 (Speakers ›
   Number of speakers) and press Re-identify. It runs with the count as a target.
2. **The browser speech meter blocks saving** until it counts 30 s, and it may undercount
   on phones. Option: let "Use this recording" work once the recording is 30 s long, and let
   the server's voice detector decide. Say if you want it.
3. **Notice:** nobody qualified. Should colleagues without a voiceprint get a re-record
   invitation instead?
