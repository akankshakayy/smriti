# Open-source speech-to-text candidates (plan 4.13)

Date: 2026-11-26 · Branch: `feat/stt-candidates-4.13` · Plan: `docs/stt-plan.md` (step 3 groundwork) · Status: **In Progress** (harness merged; accuracy waits for verified references, 4.2)

## What was built

The three open-source candidates from the STT plan run **on premises** as evaluation-only providers. The transcribe stage does not use them; replacing Sarvam is 4.14.

- `worker/src/smriti_worker/candidates/`: `Transcriber` implementations for **Tara** (`Trelis/tara`, mixedcode mode, detects when the 30 s window runs out of tokens), **Indic-Transcribe core** and **flex** (`bodhan-ai/...`, gated, `HF_TOKEN`; flex in `mixed` mode: Hindi in Devanagari, English and digits in Latin), and a `Diarizer` for **Tiron** that keeps only its speaker segments and discards its text. Weights load from Hugging Face at **pinned revisions** (`*_REVISION`). The model code was read at those revisions before use. Indic-Transcribe's bundled code breaks under transformers 5 (it returned 1–3 words per turn or looped), so it gets its own environment (`scripts/stt_candidates/requirements-indic.txt`, transformers 4.57.6).
- `python -m smriti_eval candidate-drafts --asr-provider <tara|indic_transcribe_core|indic_transcribe_flex>`: diarizes each golden call with sherpa-onnx. It transcribes in two ways, as ≤29.5 s **pieces** of the whole track and per speaker **turn** (the architecture the STT plan proposes). Both are written as drafts in the sample (`drafts/<provider>_<mode>_<variant>.json`), with timings, real-time factor (RTF) and memory per call in `eval/results/candidates/`.
- `python -m smriti_eval diarizer-compare`: Tiron vs sherpa-onnx. It reports agreement (DER of one against the other, and of each against Sarvam's labels), speaker counts and speech seconds. This measures agreement, not accuracy.
- `python -m smriti_eval draft-coverage`: words, lines and speech seconds of every draft per call. This is **coverage, not accuracy**. It prints counts only, never text.
- `scripts/stt_candidates/server.py` (`upload`, `setup`, `run`, `status`, `fetch`): runs the jobs on the R730 host CPU over the existing SSH login. The audio is already there (eval-data) and nothing leaves Eko's machines. The token goes through ssh stdin and is never printed. Jobs use 16 of the 40 threads because the host is shared.
- Settings are `CANDIDATE_*`, `TARA_*`, `TIRON_*`, `INDIC_TRANSCRIBE_*` and `HF_TOKEN` (now in `.env.example`). No model names, revisions or devices are hard-coded (rule 7).

## Results so far (20 Sahayak RM–CSP calls, 1,706 s of audio, R730 CPU, 16 threads, float32)

| candidate | RTF pieces | RTF turns | peak memory | words (pieces / turns) |
|---|---:|---:|---:|---:|
| Indic-Transcribe core | 0.36 | 0.39 | 5.6 GB | 4,765 / 5,198 |
| Indic-Transcribe flex (mixed) | 0.44 | 0.47 | 5.7 GB | 4,579 / 4,710 |
| Tara (mixedcode) | 1.91 | 4.68 | 9.3 GB | 4,196 / 5,018 |
| *for scale:* Sarvam / faster-whisper drafts | – | – | – | 5,313 / 3,463 words |

- **Speed:** Indic-Transcribe runs about 2.5× faster than real time on the CPU alone. Tara is too slow on the CPU (turns: 4.7× slower than real time) and needs the GPU.
- **Coverage** (not accuracy): the per-turn variants produce about as many words as Sarvam. Faster-whisper produces about a third fewer. Word count says nothing about correctness: more words may also mean repetition or hallucination.
- **No `window_token_limit_reached`** for Indic-Transcribe on any call.
### Tiron vs sherpa-onnx as diarizer (added 2026-11-27; `eval/results/candidates/20261126T140508Z-diarizer-compare.json`)

Agreement only. Sarvam's speaker labels are another model's output, not a reference. Every call has 2 speakers (one RM, one CSP).

| diarizer | RTF | right speaker count (2) | speakers found | DER vs Sarvam's labels (audio-weighted) | closer to Sarvam |
|---|---:|---:|---:|---:|---:|
| sherpa-onnx (current) | 0.19 | 5 / 20 | 1–8 | 0.33 | 14 / 20 calls |
| Tiron (text discarded) | 4.4 (without the first call's download) | 12 / 20 | 1–3 | 0.40 | 6 / 20 calls |

- DER between the two diarizers: 0.44. They disagree a lot, and neither is checked against verified turns.
- Tiron's speaker counts are closer to the truth: sherpa-onnx often splits one voice into 3–8 speakers. But its turn boundaries match Sarvam's less well. It finds a single speaker on 4 calls.
- Speed: about 23× slower than sherpa-onnx on the CPU (2 h 21 min for 28 min of audio, 13.7 GB peak). That is only workable on the GPU.
- Not decidable until reference turns exist. Then score DER and cpWER per call. A likely cheap win either way is to cap sherpa-onnx at the known number of speakers for phone calls.

## Checks

`make lint`, `make test-integration` (847 passed), `make web-test` (104 passed), `make web-build`: all exit 0 (stop-on-failure script). New tests: `worker/tests/test_candidates.py`, `eval/tests/test_candidates_eval.py` (fake models; no downloads in tests).

Task tracker: the plan row for 4.13 was updated (In Progress, Start 2026-11-26, Due 2026-12-09, blocker named, notes), followed by `make tracker`. `make tracker-check` passed (223 rows, 0 warnings). Manual section 5 checklist on the 4.13 row: project name, P0 priority, status In Progress with both dates, a named dependency/blocker, Friday Win present, Reviewer N/A, Review Result empty. All passed.

## Not done / open

- **No accuracy scores yet.** All 20 calls are `to_correct` and 2 meeting samples are `draft`. Every WER comparison of Sarvam vs Indic vs Tara waits for typed, verified references (`make golden-correct`, 4.2). Until then, nothing here supports a choice between models.
- The golden set covers phone calls only (in-room and online clips are deferred), so per-recording-type results are not possible yet.
- GPU runs (bfloat16) once the server's GPU arrives. Tara and Tiron are only practical there.
- The Indic-Transcribe licence needs legal review before it is offered as a service to anyone else (4.17).
