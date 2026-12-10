# 10.49–10.53 Speaker separation on 2/12/26: measure first, then fix (10-Dec, part 1)

Asked on 10-Dec: fix speaker separation before naming, and never force a name. Branch
`feat/speaker-separation`. This is part 1: the measuring tool, the Re-identify fix
that has to come before any re-run, and the voice eval crash fix. The measured numbers come from
the server at start-up and are added in part 2. No numbers here are made up or estimated.

## Found before building

1. **Re-identify deleted every confirmed name of the meeting** (`diarize.py`, since 10.20).
   Re-running 2/12/26 would have wiped your names. Fixed below (10.53).
2. **The voice eval never finished on the server.** Its model comparison started a child
   process inside a daemonic job process, which crashed all 3 attempts in r0045. Fixed (see
   `reports/2026-12-10-open-set-voice-matching.md`).
3. **2/12/26 as the server saw it at r0045's start (12:39 IST):**
   - 4 speakers: 1 marked Not enrolled, holding 66% of the speech; 3 unlabelled.
   - 1 h 46 min of speech.
   - Transcribed and diarized by the Indic worker, using the same sherpa-onnx models as the app.

   With a speaker count much higher than 4, at least one speaker must hold several people.

## Built

### 10.49 Measuring speaker separation against your corrections (`diar_eval` stage)

- **Reference:** each line with its speaker as you corrected it: moves, merges and splits;
  two labels confirmed as the same enrolled person count as one person. "Me" (the
  recorder's own mic in an online meeting) is left out.
- **Scored:** what the meeting got (each line's diarized label), and fresh runs of the
  batch diarizer on the same audio.
- **Numbers per run** (frame-based at 100 ms over the time your lines cover, like the
  diarization error rate):
  - missed, false and confusion;
  - speaker-count error;
  - speakers holding two or more people (a second person with ≥ 10% and ≥ 15 s);
  - people split across speakers;
  - error rates on **short turns** (< 2 s) and on **overlapping speech**, kept apart;
  - per person (by size, no names): correct share, how many speakers they ended up in, and the main speaker's share;
  - how many lines and seconds you corrected.
- **Missed and false speech overall:** speech the transcript has no line for, and lines over
  silence. Measured against voice activity detection (Silero), because nobody has marked
  speech in time.
- **Caveat** (printed in every result): lines you did not correct count as right. So unless
  the whole meeting was checked, the errors are a **floor**.
- **Variants run in the app (first half of 10.50):** sherpa-onnx at the deployed clustering threshold, at
  0.6 / 0.7 / 0.8, and with your speaker count as a target. Each has CPU seconds per audio hour,
  threads and peak memory.
- Numbers only: `DIAR EVAL STORED / SPEECH / VARIANT {…}` log lines and an `eval_runs` row
  (suite `speaker_separation`, on the performance dashboard). Queued at every start for
  `OPS_DIAR_EVAL_MEETINGS="2/12/26"`. Heavy stage, 12 h limit.

### 10.53 (part) Re-identify keeps what you decided

- **Decided lines** stay with their speaker; only the rest is clustered again. Decided means:
  - lines of a speaker with a confirmed name, an accepted suggestion or "Not enrolled";
  - every line you moved.

  "Unknown" is nobody's name, so those speakers are clustered again.
- A new piece lying mostly (≥ 50%) inside one decided speaker's lines keeps that label.
  Anything else goes to the clustering, under labels the meeting never had, so no old label
  is reused for another voice.
- Confirmed names stay. Naming edits are copied to the new version, marked `carried_from`,
  so the answer key still sees them. A text correction comes along when its line comes back
  with the same span.
- The audit entry gives kept speakers, pieces and seconds, names kept, edits and corrections
  carried, and corrections that could not be carried.
- The editor's hint now says decided speakers are kept.

**2/12/26 has not been re-run.** That happens only after the best setup is picked (10.53),
as you asked.

## Tests

- `worker/tests/test_diar_score.py` (7): perfect separation, two people in one speaker, one
  person split, short turns and overlap apart, another diarizer's turns, turns of one person, VAD.
- `worker/tests/test_keep_decided.py` (3): decided speech keeps its label and the rest is
  renumbered after old labels; a piece only partly inside is left to clustering; another track does not pin.
- `worker/tests/test_keep_decided_flow.py` (integration): a Not enrolled speaker, a moved line
  and a text correction survive Re-identify. The answer key sees them, and the reference
  reads the moved line as corrected.
- `worker/tests/test_speaker_count.py`: a confirmed name now survives Re-identify on the same speech.
- `worker/tests/test_voice_eval_units.py`: the model comparison runs inside a daemonic process.

## Next (part 2)

1. Read the `DIAR EVAL` numbers from the server and add them here.
2. 10.50: pyannote community-1 and NeMo on the R730 host, as a trial job like the
   enhancement trial. Only speaker times and anonymous labels come back, scored in the app
   on the same reference. Licences:
   - **pyannote community-1:** CC-BY-4.0 but gated on Hugging Face, so the terms must be
     accepted with a Hugging Face account and a read token given to the host.
   - **DiariZen:** weights CC BY-NC 4.0 (non-commercial), so not usable for Smriti and not run unless you say so.
   - **NeMo Sortformer:** CC BY-NC 4.0 and at most 4 speakers, so out.
   - **NeMo's clustering diarizer** (TitaNet + MSDD): licence to confirm.
3. 10.51 enrolled voices during separation and 10.52 sentence-aware boundaries, scored on the same reference.
4. 10.53: apply the best by the numbers, re-run 2/12/26 keeping decided speakers, and tell you when to review.

Sources for the licences:
- [pyannote community-1](https://huggingface.co/pyannote/speaker-diarization-community-1)
- [DiariZen (BUT-FIT)](https://hug-proxy.pages.dev/BUT-FIT/diarizen-wavlm-large-s80-md)
- [NeMo Sortformer](https://huggingface.co/nvidia/diar_sortformer_4spk-v1)

## Merge gate and tracker

- Merged only after all four checks exited 0: `make lint`, `make test-integration`
  (1267 passed, 8 skipped), `make web-test` (251 passed) and `make web-build`. No migration.
- Plan rows 10.49–10.53 added under phase 10, with the formulas, the phase header range and
  the status validation extended. 10.49 and 10.53 are In progress (started 2026-12-10); 10.50–10.52
  are To Be Started.
- `make tracker` and `make tracker-check` pass.
- Manual section 5 checklist on rows 10.49–10.53: project "Meeting Summary", P0, statuses
  allowed, dates by status, blocker "None", Friday Win in every row, Reviewer N/A, Review
  Result empty, Notes pointing here. Passed. Nothing is reported Done yet.
