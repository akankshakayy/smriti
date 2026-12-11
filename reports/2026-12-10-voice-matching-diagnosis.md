# Why voice matching cannot tell people apart on 2/12/26, and the fix (plan 10.59)

Date: 2026-12-10 – 2026-12-11 · Branch: `fix/voice-matching-diagnosis` · Numbers only.

## What was asked
On 2/12/26, 18 of 19 voices came out "could be A or B", with every score between 0.76 and 0.93 (10.58). Find out why and fix it, fastest checks first. Unknown is still better than a wrong name.
1. Sanity check of the voiceprints against each other and against each person's enrollment parts.
2. If 10.38 learning changed voiceprints, compare with enrollment-only prints and use those until learning is shown not to hurt.
3. Centring and AS-norm. Report the same-person vs different-person score spread.
4. Room-mic mismatch: dereverberation before embedding, and in-room speech from labelled meetings as extra enrollment.
5. Stronger models (CAM++, ERes2NetV2, a larger WeSpeaker ResNet): licence, CPU speed, score spread, and whether voiceprints can be recomputed without re-recording.
6. Re-match 2/12/26 with the best combination as another new speaker version (nothing overwritten).

## First finding, measured locally (minutes)
Checked on the golden phone calls, whose drafts carry speaker labels: 20 voices, same person = two halves of one speaker's speech, different people = the two sides of one call. 5th / 50th / 95th percentiles.

**The production model squeezes every score together.** WeSpeaker ResNet34 (production):

| Scoring | Same person | Different people | Equal error rate |
|---|---|---|---|
| raw cosine | 0.93 / 0.96 / 0.98 | 0.75 / 0.87 / 0.90 | 0.056 |
| centred | 0.38 / 0.79 / 0.94 | −0.45 / 0.04 / 0.76 | 0.278 |

- Different people score 0.75–0.90 with each other under the production model. The threshold (0.5, or 0.65 with no attendee list) sits far below where every score lands, so only the 0.1 margin decides, and it almost always says "could be A or B". That is exactly the 2/12/26 picture.
- The mean vector of all embeddings is long (|mean| 0.887 across voices): one shared direction dominates every embedding.
- Ruled out: sample rate (16 kHz everywhere), the model files (all sha256 checksums match), and input scale. Feeding int16-scale audio, which WeSpeaker was trained on, made it worse (different people 0.93 / 0.97 / 0.99, equal error rate 0.200), so the current [−1, 1] input stays.
- Centring alone does not rescue ResNet34 (equal error rate rises to 0.278): its useful information is small next to the shared direction.

**Stronger models separate people far better** (raw cosine, same protocol, CPU real-time factor on this machine):

| Model | Same person | Different people | EER (raw / centred) | RTF | Licence |
|---|---|---|---|---|---|
| WeSpeaker ResNet34 (production) | 0.93 / 0.96 / 0.98 | 0.75 / 0.87 / 0.90 | 0.056 / 0.278 | 0.020 | CC-BY-4.0 weights, Apache-2.0 code |
| WeSpeaker CAM++ | 0.66 / 0.83 / 0.91 | 0.24 / 0.35 / 0.59 | 0.056 / 0.050 | 0.0075 | CC-BY-4.0 weights, Apache-2.0 code |
| 3D-Speaker CAM++ (VoxCeleb) | 0.67 / 0.84 / 0.93 | 0.27 / 0.40 / 0.61 | 0.056 / 0.050 | 0.0084 | Apache-2.0 code; weights' licence not stated |
| 3D-Speaker CAM++ (zh-en common) | 0.78 / 0.87 / 0.93 | 0.37 / 0.52 / 0.77 | 0.056 / 0.056 | 0.0082 | Apache-2.0 code; weights' licence not stated |
| 3D-Speaker ERes2NetV2 | 0.76 / 0.89 / 0.94 | 0.45 / 0.60 / 0.78 | 0.100 / 0.167 | 0.061 | Apache-2.0 code; weights' licence not stated |
| WeSpeaker ResNet152 | 0.65 / 0.82 / 0.91 | 0.23 / 0.40 / 0.70 | 0.111 / 0.100 | 0.065 | CC-BY-4.0 weights, Apache-2.0 code |
| 3D-Speaker ERes2Net large | 0.60 / 0.81 / 0.89 | 0.30 / 0.40 / 0.64 | 0.111 / 0.100 | 0.087 | Apache-2.0 code; weights' licence not stated |

- CAM++ (WeSpeaker) is the best of these: a clear gap between same and different people, the lowest equal error rate once centred, about 2.7× faster than production, and a clean licence. The 3D-Speaker weights have no stated licence, so they are measured but not proposed.
- These are phone calls (small sample, 20 voices); the server run below measures the same on 2/12/26's room mic.

**Re-recording.** Enrollment audio is deleted after the voiceprint is made (by design), so a new model cannot recompute voiceprints from stored audio. The server run reports how many enrollments still have audio. Recomputing can instead use **in-room speech confirmed in labelled meetings** (step 4), and anyone without enough of it re-records once on `/voice`.

## What changed in the app
1. **Enrollment-only matching (step 2).** `SPEAKER_MATCH_USE_LEARNED` (default `false`): every matcher (identify speakers, speaker versions, voice eval) now compares with the enrollment part of the voiceprint (the anchor), not the learned mix. Learning still records what it would add, so it can be switched back once it is shown not to hurt. One SQL expression (`speaker_id.matching.print_column`).
2. **Diagnosis stage `voice_diag`** (heavy, `smriti_worker.voice_diag`, queued once at start-up by `OPS_VOICE_DIAG_MEETINGS = "2/12/26"`). Numbers only, logged as `VOICE DIAG <section> {…}`:
   - **PRINTS:** every enrolled voiceprint against every other (learned and enrollment-only), the mean vector's length, how far learning moved each print, the two devices of people who recorded twice, model and dimension of every print, and how many enrollments still have audio.
   - **TRUTH:** labelled speech from the answer key (labelling mode) where it exists, else confirmed names and "Not enrolled" marks. Lines are cut at 5-minute block edges: odd blocks give 20 s trials, even blocks up to 60 s of in-room speech per person and meeting.
   - **VARIANTS:** per model (production + the stronger candidates, sha256-pinned), voiceprints (learned / enrollment / enrollment + in-room speech / in-room only, the in-room part from other meetings only where it is used for the target), scoring (raw / centred on a public cohort / AS-norm against public voices plus other meetings' not-enrolled voices, in memory only) and preprocessing (none / WPE dereverberation, `smriti_worker.dereverb`). Each reports same vs different-person spreads, the top score of not-enrolled trials, top-1 accuracy, equal error rate, and the threshold and margin that give the most names at a wrong-name rate of at most `VOICE_TARGET_WRONG_RATE` (fitted, and cross-fitted on held-out halves for an honest coverage).
   - **MODELS:** licence, size, load time, CPU speed.
   - **NEW VERSION:** the best variant whose voiceprints do not come from 2/12/26 itself (ranked by cross-fitted coverage at the wrong-name target, then equal error rate) matches 2/12/26's speaker version again, as **another** speaker version: same turns, nothing overwritten, no names written.
3. **Speakers tab.** With more than one new version, a *Version* picker lists them newest first with how each was matched (e.g. "CAM++ · enrollment + in-room speech from other meetings · normalized scores (AS-norm)"); the panel says the same.

Tests: `backend/tests/integration/test_voice_diag.py` (a guest is never named, the enrolled voice is, the earlier version is untouched, once per meeting), `web/src/components/SpeakerVersionPanel.test.tsx`.

## Results on the server (release r0049, commit `f72c37c`, run queued 2026-12-11 05:43 UTC)

**PRINTS (17 enrolled people, 20 enrollments, production model, 256 dimensions).** 5th / 50th / 95th percentiles:

| | Different people | Above 0.5 | Above 0.8 |
|---|---|---|---|
| Voiceprint vs voiceprint, raw | 0.47 / 0.72 / 0.88 (min 0.41, max 0.93) | 123 of 136 | 31 of 136 |
| Voiceprint vs voiceprint, centred | 0.02 / 0.36 / 0.74 | – | – |
| 80 public voices (LibriSpeech) vs each other | 0.41 / 0.61 / 0.80 | – | – |

- **Sanity check fails, and the cause is the model, not a bug in our data.** Different people score well above 0.5 with each other, but so do 80 unrelated public voices. The mean vector is long (0.847): one shared direction dominates every embedding. All prints come from the same model at the same dimension (256), so there is no mixed-model bug.
- **Learning (10.38) is not the cause.** No voiceprint has learned anything (`learned_people` 0). The learned and enrollment-only prints are identical (1.000 for all 17), and so are the two devices of the 2 people who recorded twice. Matching now uses enrollment-only prints anyway (step 2).
- **Enrollment audio kept: 0 of 20.** A stronger model (CAM++) cannot recompute voiceprints from stored audio. It needs confirmed in-room speech or one re-recording per person.

**TRUTH: there is no labelled speech to measure against.**
- 2/12/26 has no answer key and no confirmed names (`target_found: false`).
- In the whole organization, 1 meeting has 1 speaker marked "Not enrolled" (74 trials, 1,480 s), and **no enrolled person is confirmed in any meeting**.
- So every variant (every model, voiceprint source, scoring and dereverberation) had 0 scorable enrolled trials: no score spread, no error rate and no threshold could be fitted.

**NEW VERSION: none.** The stage picks a combination only from measured, cross-fitted results, so it made no version. That is the safe outcome (unknown over a wrong name). The run's last lines (`SUMMARY`, `DONE`) rolled out of the server log, which keeps only 2,000 lines. Next time the summary should also be stored as an `eval_runs` row.

## Blocked on labelled speech
- **To unblock:** label at least 20–30 minutes of 2/12/26 in labelling mode (`/conversations/<id>/label`), covering several enrolled people, or confirm names in the speaker editor.
- **Then:** the next start-up re-queues the diagnosis automatically (no version has been made yet). It measures every combination on that speech and makes the new version with the best one only if its wrong-name rate is at or below the target.
- **Not done without labels:** a version with the production model plus AS-norm at the uncalibrated default bars. It could give wrong names, and nothing could check them.

## Checks
- `make lint`, `make test-integration`, `make web-test`, `make web-build`: see the merge commit.
- Tracker: 10.59 row added under phase 10 (In Progress, blocked on labelled speech for 2/12/26); `make tracker-check` passed. Manual section 5 checklist: project name, priority, status, dates by status, Friday Win, dependency/blocker named, reviewer N/A: passed.

## Outage on 2026-12-11 and fix
- From 09:22:56 UTC the app returned 502. The container stayed up, but its API and worker processes were gone (63 MB, 2 processes) and the log stopped with no error.
- Most likely cause: the `voice_diag` stage (several voice models plus 81 minutes of audio) went over the container's 2 GB memory limit. This is not confirmed: the host's kernel log could not be read from here.
- Someone restarted the app and it came back.
- Fix (r0050): `OPS_VOICE_DIAG_MEETINGS` removed from the deployment, and the `voice_diag` handler now fails at once (`PermanentError`) while that setting is empty, so a leftover job never loads the models again. Test: `worker/tests/test_voice_diag_switch.py`.
- Before the diagnosis runs again (after 2/12/26 is labelled), it must load one model at a time and stay within the memory limit.
