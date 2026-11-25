# STT evaluation metrics (STT plan, step 2: evaluation harness)

Date: 2026-11-25 · Branch: `feat/stt-eval-metrics` · Plan: `docs/stt-plan.md` ("What I want from you", item 2)

## What was built

Scoring additions to the existing transcription eval (`make eval`, `python -m smriti_eval asr`) so that Sarvam, Whisper and the open-source candidates can be compared on Eko's own golden set.

- **Script-equivalent WER/CER** (`wer_script_equivalent`, `cer_script_equivalent`): `textnorm.script_equivalent` = `basic` normalization plus a hand-checked dictionary of English words written in Devanagari (`backend/src/smriti_backend/transliteration/en_devanagari.tsv`, संडे → sunday). Deterministic and stricter than the romanized level.
- **Speaker-attributed WER** (`cpwer`, at all three levels): concatenated minimum-permutation WER (CHiME-6), on tracks with reference turns.
- **Breakdown by category**: WER per language, meeting type, overlap / no overlap, short turn / long turn. Errors are charged to reference words through one whole-track alignment (`metrics.errors_per_reference_word`), so subsets get a WER without word timings in the hypothesis (works for Sarvam's phrase-level output).
- **Glossary + script normalization as a derived version** (`smriti_backend.transcript_normalize`, `--normalize`): junk characters (U+FFFD, zero-width, a stray leading vowel sign), glossary terms and people written as in the glossary, listed English words in Roman script. No LLM; raw output never changed; digits never touched; only glossary spellings and dictionary words are ever written (rule 3).
- **Per-turn experiment** (`python -m smriti_eval asr-turns --turns diarizer|reference`): whole-track transcription vs transcribing each speaker turn on its own, the architecture the STT plan proposes. Reference turns give the upper bound of perfect diarization.
- `edit_distance` now uses `rapidfuzz` (already a dependency), so long tracks score quickly.
- `meta.json` may now say `language: bn`; `eval/README.md` documents all of the above.

## Checks

`make lint`, `make test-integration` (735 passed), `make web-test`, `make web-build`: all exit 0. New tests: `eval/tests/test_breakdown.py`, `test_normalized.py`, `test_turns.py`, `backend/tests/test_transcript_normalize.py`.

## Not done / open

- **No real scores yet.** Both golden samples are still `draft` (task 4.2.1); the STT plan asks for 20–30 hand-corrected clips (Hindi, Hinglish, Bengali; online and in-room). Until they are verified, every number is the pipeline scored against itself.
- **Candidate models are not providers yet.** Indic-Transcribe-core, Tara and Tiron still need `Transcriber` / `Diarizer` implementations (plan step 3, needs the GPU server) before `--asr-provider` can compare them with Sarvam.
- The transliteration dictionary is hand-checked but small; it should grow with the words the golden set shows up.
- Indic-Transcribe's licence (written approval needed to host it as a service for others) still needs legal review before any such use.
