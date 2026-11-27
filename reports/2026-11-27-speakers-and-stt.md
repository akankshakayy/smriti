# Comparison page, shrinking Indic-Transcribe, IndicConformer, speaker identification

Date: 2026-11-27 · Tasks: 4.13 (items 1-3), 10.11-10.15 (item 4) · Everything on premises (laptop or the R730 host CPU); no audio or voiceprint left Eko's machines.

| Item | Status |
|---|---|
| 1. Comparison page | **Done**, merged (`make compare-page`) |
| 2. Shrink Indic-Transcribe | **Measured; the shrunk int8 models are not usable as they are** (they repeat themselves). The bf16 drafts are still running on the R730 (bf16 is 6–7× slower here, so it is not a CPU option either way). |
| 3. IndicConformer | **Dropped** on request (the gated model was never accessible); the code stays, unused |
| 4. Speaker identification | **Done, live** (release r0010); 10.12's consent text waits for compliance |

## 1. Comparison page (4.13)

`make compare-page`, then open http://127.0.0.1:8766/. All 20 Sahayak golden calls, each with its audio and every draft side by side:

- **Systems:** Sarvam, Groq Whisper + local voices, Sahayak live, faster-whisper large-v3-turbo, Indic-Transcribe core and flex (pieces and turns), Tara (pieces and turns), and every new draft, including today's shrunk ones. `drafts/*.json` are read on each request, so new drafts appear on reload after `make eval-sync`.
- **Each line:** time and speaker label. **Each system:** words, lines and speakers. Clicking a line plays that moment; checkboxes show or hide systems (remembered); "Follow playback" highlights the line being played.
- **Label:** "Coverage, not accuracy" at the top.
- **Local only:** a server on 127.0.0.1 that refuses other hosts, read-only, and loads nothing from outside (CSP). The data stays in the git-ignored `eval/golden`; the page code is in git (`eval/src/smriti_eval/compare.py`, `compare_page.html`) and is not in the deployed image (a test checks the Dockerfile).
- Tests: `eval/tests/test_compare.py`.

## 2. Shrinking Indic-Transcribe (4.13)

Built:
- `CANDIDATE_QUANTIZATION` = `none` | `int8_dynamic` (torch dynamic int8 for every linear layer except the encoder's input projection, which the model reads its dtype from) | `onnx_int8_encoder` (the encoder exported to ONNX, checked against torch at a second input length, int8-quantized and run by onnxruntime; the decoder stays in torch).
- `CANDIDATE_DTYPE=bfloat16`.
- Drafts get a suffix (`_int8`, `_onnx_int8`, `_bf16`), so the float32 drafts are never overwritten.
- New commands: `candidate-drafts --timing-only`; `candidate-memory` (sequential pipeline: diarize every call, unload the diarizer, then load the recognizer and transcribe); `candidate-agreement` (WER of each shrunk draft against its float32 draft).
- `server.py queue` runs job lists on the R730.

ONNX int8 export: **feasible for the encoder** (done, verified at another length). A full ONNX model with the decoder loop was not attempted: it means exporting the decoder with its cache and re-implementing the search.

### Speed

Real-time factor (seconds of processing per second of audio, so lower is faster). Pieces variant, the same 3 calls (182 s of audio) for every setting; the host is shared, so timings carry some noise.

| Model | Precision | RTF, 2 threads | RTF, 4 threads | RTF, 8 threads |
|---|---|---:|---:|---:|
| core | float32 | 0.79 | 0.51 | 0.38 |
| core | bf16 | 3.57 | 2.89 | 2.56 |
| core | int8 | 0.36 | 0.30 | 0.28 |
| core | ONNX int8 encoder | 0.58 | 0.37 | 0.32 |
| flex | float32 | 0.62 | 0.48 | 0.39 |
| flex | bf16 | 3.49 | 2.92 | 2.49 |
| flex | int8 | 0.37 | 0.35 | 0.34 |
| flex | ONNX int8 encoder | 1.67 | 1.21 | 1.01 |

bf16 is 6–7× slower than float32: these Xeons have no native bf16 support.

### Memory: the sequential pipeline (diarize, unload, transcribe; 8 threads)

| Model | Precision | Pipeline peak | After diarizing | After unloading the diarizer | Recognizer load | ASR RTF (turns) |
|---|---|---:|---:|---:|---:|---:|
| core | float32 | 5.4 GB | 0.30 GB | 0.30 GB | 6 s | 0.52 |
| core | bf16 | 7.6 GB | 0.30 GB | 0.29 GB | 6 s | 2.57 |
| core | int8 | 6.8 GB | 0.31 GB | 0.30 GB | 22 s | 0.31 |
| core | ONNX int8 | 7.1 GB | 0.29 GB | 0.30 GB | 27 s | 0.37 |
| flex | float32 | 5.4 GB | 0.30 GB | 0.30 GB | 6 s | 0.49 |
| flex | bf16 | 7.6 GB | 0.30 GB | 0.30 GB | 7 s | 2.64 |
| flex | int8 | 6.8 GB | 0.29 GB | 0.30 GB | 22 s | 0.34 |
| flex | ONNX int8 | 7.2 GB | 0.30 GB | 0.30 GB | 11 s | 1.67 |

- Diarization needs only about 0.3 GB. The recognizer sets the peak.
- **Shrinking raised the peak instead of lowering it.** Weights load in float32 and are converted afterwards, and bf16 conversion keeps both copies for a while. A real saving needs the shrunk weights saved once and loaded directly (not done).

### Quality loss: agreement with float32 on all 20 calls

A proxy, not accuracy: the float32 draft is not a reference.

| Shrunk draft | Calls | Identical | WER vs float32 (script-exact) | WER vs float32 (script-folded) |
|---|---:|---:|---:|---:|
| core int8, pieces | 20 | 0 | 0.80 | 0.79 |
| core int8, turns | 20 | 1 | 0.59 | 0.58 |
| core ONNX int8, pieces | 20 | 0 | 1.57 | 1.57 |
| flex int8, pieces | 20 | 0 | 1.48 | 1.46 |
| flex int8, turns | 20 | 0 | 1.54 | 1.52 |
| flex ONNX int8, pieces | 20 | 0 | 3.74 | 3.74 |
| bf16 (both models) | — | — | pending (running) | pending |

The cause is **repetition loops**. Immediate word repeats over all 20 calls:

| Draft | Repeats, float32 | Repeats, shrunk | Words, float32 → shrunk |
|---|---:|---:|---|
| core int8, pieces | 64 | 807 | 4,765 → 4,574 |
| core ONNX int8, pieces | 64 | 3,339 | 4,765 → 6,838 |
| flex int8, pieces | 385 | 3,410 | 4,579 → 6,811 |
| flex int8, turns | 82 | 4,755 | 4,710 → 8,447 |
| flex ONNX int8, pieces (first 12 calls) | 385 (all 20) | 8,918 | 4,579 → 9,718 (12 calls) |

**Conclusion:** per-tensor dynamic int8, whether of every linear layer or of the encoder alone, damages Indic-Transcribe enough that the decoder loops. The speed-up cannot be used as it is.

Next options, each to be measured the same way:
1. Int8 for the encoder's feed-forward layers only, keeping attention and the decoder in float32.
2. Per-channel or static (calibrated) int8.
3. Saving the shrunk weights so they are loaded directly (needed for any memory saving).
4. A GPU (bf16 / fp16), where the model cards' speeds apply.

Until one of these passes the agreement check, **float32 at 8 threads (RTF ≈ 0.4, peak 5.4 GB) is the CPU baseline.**

Flex's ONNX drafts finished at 16:00 and the agreement above covers all 20 calls (`20261127T103037Z-agreement.json`). Still running on the R730: the bf16 drafts of both models (pieces, all 20 calls) and a final `candidate-agreement`; they go in the next 4.13 report. Their results land in `eval/results/candidates/`, and the drafts appear on the comparison page after `make eval-sync`.

## 3. IndicConformer (dropped)

The AI4Bharat multilingual 600M model (MIT licence, 22 Indian languages, no English) was added as a candidate (`indic_conformer`, pinned at revision `2a77d305038d`; ctc/rnnt). The Hugging Face account behind our token was never granted access to the gated repository, so no draft exists. Dropped on request; the code stays, unused. It is noted in `docs/knowledge/open-source-radar.md`.

## 4. Speaker identification (10.11-10.15), live

- **Attendees (10.11):** entered when creating a meeting (Smriti users or guests), editable on the meeting page; the owner is always one. Only attendees can be suggested.
- **Opt-in voice enrollment (10.12):** the `/voice` page ("My voice").
  - Consent text marked [decide] for compliance; about 30 s of Hindi and English reading; a visible recording indicator.
  - The recording is AES-256-GCM encrypted at rest (`VOICEPRINT_KEY`, generated once on the server), turned into a voiceprint with our existing speaker-embedding model, then deleted.
  - The voiceprint is stored encrypted and bound to its owner. The person sees status only and can re-record or delete it at any time (immediate, audited). No API returns a voiceprint; admins have none.
- **Matching (10.13):** per diarized speaker, all of that speaker's speech is compared with the meeting's enrolled attendees only. A name and score are suggested at or above `SPEAKER_MATCH_THRESHOLD` (0.5, [decide]); otherwise the speaker is "unknown". When several speakers match one person, a merge is suggested. Speaker embeddings are never stored, and no speaker capping is applied.
- **Speaker editor (10.14), owner and editors:**
  - Changes: rename, accept or reject a suggestion, merge, move a single line (to an existing or a new speaker), mark unknown.
  - Each change is audited and goes on a corrected transcript version; the raw and diarized rows are untouched.
  - Every reader (transcript, sources, Q&A, search, summaries) shows the corrected speaker.
  - Action points follow the changes: assignees resting on the affected lines are re-checked, and both the old and the new person are notified. Suggestions alone never assign.
  - **Learning:** a confirmed name for an enrolled person refines their voiceprint from that meeting. Nobody else ever gets one; instead, after 3 meetings, they get one "invite to enroll" notification.
  - Every accepted or rejected suggestion is recorded as telemetry.
- **Eval (10.15):** suggestion accuracy, false-suggestion rate and missed enrolled attendees, daily, from people's confirmations, under "Speaker suggestions" on `/admin/performance`.
- **Visual check:** both screens in light and dark, at 1440 px and 390 px, with no console errors and no sideways scrolling. Two layout fixes followed (compact merge and move pickers; speaker labels never wrap).
- **Deploys:** r0009 (feature) and r0010 (layout). Each flagged the same server-level items as before: missing security headers, HSTS, SSH reachable from the project network, and no image scanner configured.

New dependency: pyca `cryptography` 50.0.2 (Apache-2.0 OR BSD-3-Clause), checked as the skill requires. It is in the open-source radar (`docs/knowledge/open-source-radar.md`) and the Decisions tab. Migration 0037 was checked up, down and up on a scratch database.

## Checks

| Merge | Python tests | Web tests |
|---|---|---|
| Compare page | 856 passed, 6 skipped | 113 passed |
| Speaker identification | 873 passed, 6 skipped | 119 passed |
| Layout fix | 873 passed, 6 skipped | 119 passed |
| This branch (4.13) | see the merge commit | see the merge commit |

Every merge also passed `make lint` and `make web-build`, through the stop-on-failure gate script.

New tests:
- `test_compare.py`
- shrink tests in `test_candidates_eval.py` (suffixes, agreement, timing-only, sequential memory, int8 on a toy model when torch is installed)
- `test_speaker_id.py` (15 integration tests: crypto, attendees, enrollment, matching only among enrolled attendees, the editor, action points following, learning and invitations, the eval and the dashboard)
- `test_voiceprint.py`
- `SpeakerEditor.test.tsx`, `VoicePage.test.tsx`
- updated: `test_speaker_confirmation.py`, `test_diarize.py`

## Plan and tracker

- New plan rows **10.11–10.15** under phase 10. Every reference below them was shifted (the phase 10 roll-up now covers 21 tasks). 10.11, 10.13, 10.14 and 10.15 are Done; **10.12 is In Progress** until compliance approves the consent text (due 4 Dec).
- **4.13** stays In Progress. Its notes record the comparison page, the shrink results (not usable as they are), IndicConformer dropped, and verified references still needed for any accuracy score.
- `make tracker`; `make tracker-check` passed. Its 8 warnings are the earlier ones for other tasks (0.x) whose planned start of 26 Nov has passed.
- Manual section 5 checklist on the new and changed rows (10.11–10.15, 4.13): project name, P0, status with dates, named blocker or "None", Friday Win, Reviewer N/A, Review Result empty. All passed.

## Open

- Compliance: approve the voice consent text [decide] (10.12).
- The match threshold (0.5, [decide]): set it from the dashboard's accuracy once confirmations accumulate.
- 4.13: verified references for accuracy (4.2); try the shrink options above if CPU-only serving matters.
- 4.16 ("Identify speakers by name") overlaps 10.11–10.15. Left untouched for you to close or re-scope.
- `uv.lock` has `av` 18.1.0, which is yanked (memory corruption with custom channel layouts; 18.1.1 fixes it). It predates this work and was not changed.
