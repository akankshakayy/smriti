# New speaker version of 2/12/26: pyannote community-1 and open-set voice matching (plan 10.58)

Date: 2026-12-10 · Branch: `feat/speaker-version`

## What was asked
See voice matching on 2/12/26 in the app at once, before labelling:
- Re-separate the speakers on the R730 with pyannote community-1, using the saved speaker count only as a target.
- Match every voice against all enrolled people. A name only when it passes the thresholds; otherwise "could be A or B" or Unknown.
- Save it as a new speaker version without touching the current one or any confirmed name, and switch between them on the Speakers tab.
- Per voice: name or Unknown, sureness in words, talk time, 2–3 clips.
- Progress in a file.

## How it works
1. **Queued at start-up.** The release queues the new version once (`OPS_SPEAKER_VERSION_MEETINGS = "2/12/26"`). It stops any queued long measurements (`voice_eval`, `diar_eval`; `OPS_VOICE_EVAL` is off for now) so the run is not held up behind them.
2. **Separation on the R730.** The runner (`scripts/diar_candidates/speaker_version_host.py`) runs in the R730's pyannote environment with 24 threads.
   - It claims the job with the Indic worker's service token and fetches the track while it holds the lease.
   - It runs `pyannote/speaker-diarization-community-1` (pinned `3533c8cf8e`) fully offline: no token, `HF_HUB_OFFLINE=1`, and connections allowed only to the Smriti app.
   - The saved count is a target only: the run is free first, and is repeated with `min_speakers` only if it found fewer voices.
   - It sends back times and speaker numbers only. Audio stays in a temporary folder and is deleted.
3. **Matching in the app.** The app stores the turns as "Voice 1..N" and its worker matches each voice with the production decision:
   - only clean speech counts: no other voice on the track at the same time, and not faint;
   - compared against every enrolled person in the organization, at the open-set threshold (`SPEAKER_MATCH_THRESHOLD_NO_ATTENDEES`) and margin;
   - the whole speech and its sub-segments must agree.

   Sureness:
   - **Sure:** named, at least 0.1 over the threshold, and a wide lead over the next person.
   - **Likely:** named, but closer to the bar.
   - **Could be A or B:** two enrolled voices are too close to tell apart.
   - **Unknown:** the reason is shown.

   No name is ever forced.
4. **Nothing current changes.** The result is a `speaker_versions` row holding numbers and user ids. It writes no speaker names, suggestions or transcript versions; the meeting's current version and confirmed names are untouched (tested).
5. **Speakers tab.** **Current | New (pyannote)** switch. The link `/conversations/<id>?tab=speakers&speakers=new` opens the new version directly. Per voice: the name, "A or B", or Unknown; sureness in words; talk time; and up to 3 clips of about 5 s spread over the meeting (owner and editors can play them).

## Progress and results file
- **Progress (R730):** `~/conversational_intelligence/logs/speaker-version-2-12-26.log`. Times and numbers per step: ready, claimed, separating, separated, re-separated with target, sent, failed.
- **Matching (app log):** `SPEAKER VERSION MATCHING / VOICE / READY` lines.
- **Results:** below, in this report.

## Results
Run on release r0048 (commit `637650b`). Numbers only.

**Separation (R730, pyannote community-1, 24 threads)**
- Audio: 4,841 s (80.7 min), one mic track; saved count (target) 19.
- Free run: 16 voices in 4,200 s. Fewer than the target, so it re-ran with `min_speakers=19`: 19 voices in 3,859 s.
- Wall time 8,116 s (2 h 15 min), real-time factor 1.68; CPU 100,116 s (74,450 CPU-s per audio hour); peak memory 3.15 GB.
- 1,580 turns stored as Voice 1..19.

**Matching (app worker, 17 enrolled people, threshold 0.65, margin 0.1, 204 s)**
- Sure: 0 · Likely: 1 (Voice 18) · Could be A or B: 18 · Unknown: 0.
- Clean speech per voice: 102–409 s, so every voice had enough.
- Best scores 0.78–0.93, second best 0.76–0.90. The lead over the second person was 0.005–0.063 for the 18 ambiguous voices; only Voice 18 cleared the 0.1 margin (0.918 vs 0.818).

**What this means**
- No wrong name was forced: the margin rule did its job.
- But raw cosine scores do not tell people apart on this meeting's room mic: every voice scores 0.76+ against at least two enrolled people. The threshold (0.65) is far below where the scores sit, so the margin alone decides, and it almost always says "could be A or B".
- Next: score normalization against an outside cohort (10.45, AS-norm) and stronger embedding models (10.46) before this version can name people. The labelling page (10.54–10.57) can now give the answer key to measure them on 2/12/26.
- Separation is slow (2 h 15 min for 81 min of audio on CPU) and the free run found 16 of 19 voices; compare with the other candidates in 10.50.

Open it: `/conversations/<id>?tab=speakers&speakers=new` for 2/12/26.

## Checks
- Tests: `backend/tests/integration/test_speaker_versions.py` (2). They cover:
  - queued once, with the measurements stopped;
  - the app's worker never takes the R730's job;
  - claim, target count and track fetch under the lease;
  - text in the metrics refused;
  - turns stored, matching queued and run;
  - an enrolled voice named, a voice that is not enrolled left Unknown;
  - no suggestions written and the confirmed name kept;
  - a failed R730 run fails the version without falling back to transcription;
  - people outside the meeting get 404.
- R730 runner: dry run loaded community-1 offline and reached the app.
- Merge gate and tracker: see the merge.
