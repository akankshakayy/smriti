# Evaluation (`/eval`)

Golden datasets and the runners that score the pipeline against them. They are the regression gate: no prompt, model or pipeline change ships if golden scores drop (CLAUDE.md, "Harness engineering").

`make eval` runs every suite: transcription (below) and search. A suite with no verified samples is reported as skipped.

## Transcription and diarization

```bash
make eval                                             # score every verified sample
uv run python -m smriti_eval asr --sample seo-ai-agents
uv run python -m smriti_eval asr --include-drafts     # smoke test on uncorrected drafts
```

Each sample's tracks run through the worker's own `Transcriber` and `Diarizer`, with the same `ASR_*` and `DIARIZATION_*` settings from `.env`. Reported per track, per sample and in total (weighted by length):

| Metric | Meaning |
|---|---|
| `wer`, `cer` | word / character error rate after **romanized** normalization: Devanagari and Roman spellings of the same word match (मीटिंग = meeting, ठीक = theek). The headline numbers. |
| `wer_basic`, `cer_basic` | same, but only case, punctuation, danda, nukta and chandrabindu normalized: writing a word in the other script counts as an error |
| `wer_script_equivalent`, `cer_script_equivalent` | `basic`, plus every English word written in Devanagari that the hand-checked dictionary (`backend/src/smriti_backend/transliteration/en_devanagari.tsv`) lists counts in its Roman spelling (संडे = sunday). Stricter than romanized: Hindi written in Roman, or a misspelling, is still an error |
| `cpwer` (+ `_basic`, `_script_equivalent`) | speaker-attributed WER (concatenated minimum-permutation, as in CHiME-6): each reference speaker's words against one diarized speaker's words, best mapping; extra speakers count as all deletions/insertions. Equal to `wer` when every word went to the right speaker. Only for tracks with `reference_turns.tsv` |
| `missed_speech_s` | seconds of reference speech with no ASR segment at all (dropped or skipped audio) |
| `der` | diarization error rate: (missed + false alarm + speaker confusion) / reference speaker time; 10 ms frames, no collar, best speaker mapping |
| `asr_rtf`, `diarization_rtf` | processing time / audio time (below 1 = faster than real time) |

The romanized form is deliberately lossy (vowel length, aspiration and medial "a" are ignored, so "launch" and "lunch" match). That keeps Hinglish spelling variety from counting as errors, at the cost of a few accidental matches. Both levels go through the same code for reference and hypothesis: `src/smriti_eval/normalize.py`.

**By category** (`breakdown` in the results, printed under the table): WER per `language:<x>` and `meeting_type:<x>` (from `meta.json`), per `overlap` / `no_overlap` (a reference line overlapping another speaker's turn on any track by at least 200 ms) and per `short_turn` / `long_turn` (turns under 2 s). Errors are charged to reference words by one whole-track alignment (insertions to the word before them), so a subset of lines gets its own WER without word timings in the hypothesis: `src/smriti_eval/breakdown.py`.

**Normalized derived version** (`--normalize`): the recognizer's output also goes through `smriti_backend.transcript_normalize` (junk characters removed, glossary terms and people written as in the glossary, listed English words in Roman script; no LLM, raw output untouched) and is scored next to it (`normalized_totals`). The glossary is Smriti's own glossary and people tables when the database is reachable, plus `golden/glossary.tsv` (`term<TAB>alias|alias`, `#` comments).

**Per-turn transcription experiment** (`python -m smriti_eval asr-turns [--turns diarizer|reference]`): the same recognizer on whole-track pieces versus on each speaker turn cut out (same-speaker turns under 1 s apart merged, 200 ms padding, cuts over 30 s split at their quietest moment), turns from the diarizer or from `reference_turns.tsv` (perfect diarization, an upper bound). Results: `results/asr-turns/`.

Each run is saved as `results/asr/<UTC time>-<commit>.json`: the git commit (and whether the tree was dirty), every ASR/diarization setting, the per-sample metrics and the hypothesis text. `results/` is git-ignored because it holds meeting content.

## The golden set: `golden/asr/<sample>/`

```
meta.json                  id, title, language, meeting_type, reference_status, tracks + sha256
audio/mic.wav              one file per track (mic, system); checked by sha256
reference_transcript.txt   [mic 0:13.94-0:43.06] what was said, exactly as spoken
reference_turns.tsv        track <TAB> start <TAB> end <TAB> speaker   (seconds)
```

`reference_status` is `to_correct`, `draft` or `verified`. Only verified samples are scored. A `draft` is the pipeline's own output used as reference (scored only with `--include-drafts`, as a smoke test); a `to_correct` sample has no typed reference yet and is never scored. Samples may also carry `drafts/<name>.json`: recognizer outputs for comparison while typing the reference, each marked `on_prem` true or false. The full format is in `golden/asr/meta.schema.json`.

Every sample is tagged by `source` (`smriti_meeting`, `sahayak_call`), `meeting_type` (`online`, `in_room`, `phone`), `language`, `speakers`, `roles` and `tags` (`noisy`, `overlap`), and scores are broken down by each of them. Tags are detected at import (`detected` keeps the SNR, overlap seconds and Latin word share behind them) and confirmed by the person correcting. A language with no verified words, such as Bengali today, is reported as **not measured**.

**Coverage line.** Meeting clips are deferred (owner decision, 25-Nov-2026), so the golden set is phone calls only. Every suite prints, before and after its results, and stores in its result file (`golden_coverage`), a line computed from the samples' `meta.json` (`smriti_eval.coverage`; drafts do not count): "Golden set covers phone calls only (20 Sahayak calls). No meeting audio yet — results don't yet apply to online or in-room meetings." The correction page's index shows it too. It disappears by itself once an `online` or `in_room` sample is in the set.

### Golden clips: Sahayak calls and meeting clips (plan 4.2.2)

```bash
uv run python -m smriti_eval golden-import-calls <stt_bench dir> <compare_share.html>   # RM-CSP calls
make golden-fetch                 # copies meetings from the Smriti server: asks for YOUR login
uv run python -m smriti_eval golden-clips <conversation id>=3 ...   # 2-5 min clips, best windows
ASR_PROVIDER=faster_whisper uv run python -m smriti_eval golden-draft   # add on-prem drafts
make golden-correct               # correction page: http://127.0.0.1:8765/
```

- **Calls** (`sahayak-call-<id>`, one mixed `call` track, `phone`, 2 speakers, RM/CSP): the original MP3 from the Sahayak server when it is available locally (checked against the server's file size and the page's embedded copy), else the audio embedded in the page (noted as possibly re-compressed). The page's three transcripts become drafts as they are: none was made on-prem (the live site and "Whisper" used Groq; Sarvam is Sarvam) and **no audio is sent anywhere again**. No phone number or caller name is copied.
- **Meeting clips** (`meeting-<id8>-clip<n>`): `golden-fetch` logs in to the Smriti API as you (password typed at the prompt, never stored; every read audited) and copies tracks and the current transcript into `golden/sources/<conversation id>/`. `golden-clips` picks windows of 2-5 minutes that start and end at line boundaries, with the most speakers, then the most overlap, cuts every track at the same times (16 kHz WAV), and keeps the meeting's transcript as a draft. A Sarvam transcript is used only for meetings in `CLOUD_ALLOWED_RECORDINGS`.
- **On-prem drafts**: `golden-draft` runs `ASR_PROVIDER` plus the diarizer on every sample without that draft, and refuses a cloud recognizer.
- **Correcting** (`make golden-correct`, 127.0.0.1 only): one page per sample with the audio (tracks played together, speed control, keys), every draft side by side (click a line to jump to it), and an editor that **starts empty**. You type the reference yourself; the only help is an optional timing skeleton from a draft (times only, no words, no speakers). *Save* writes `reference_transcript.txt` and `reference_turns.tsv` and logs who (the name typed on the page and the machine user) and when in `meta.json` `corrections`; the sample stays `to_correct`. *Save and mark verified* (every line needs text and a speaker) sets `verified_by` / `verified_at`, and only then is the sample scored. Saving a verified sample again without verifying takes it out of scoring. Unsaved edits are kept in the browser until saved.
- **Reference conventions** ([`golden/CONVENTIONS.md`](golden/CONVENTIONS.md), shown in a collapsible panel on every correction page): English in Latin script, Hindi in Devanagari, numbers as digits, glossary spellings, fillers written, `[unclear]` for words you can't make out, overlapping speech as separate timed lines. The scorer applies them to both sides (`smriti_eval.numbers`, `normalize.words`, `metrics.align`): number words in Devanagari, Roman Hindi and English become digits before comparing (a run of number words is one number; neighbouring numbers stay separate; digits are never phonetic-keyed); each `[unclear]` matches any run of hypothesis words at no cost, so the span and the words aligned to it are left out of WER, cpWER and CER, and `unclear_spans` / `unclear_excluded_words` report how much.

Run `make eval-sync` afterwards: the golden data, the fetched meetings (`golden/sources/`) included, is kept on Eko's server and never in git.

### Adding a sample from a recording in Smriti

```bash
make eval-draft CONVERSATION=<conversation id> SAMPLE=<name>
```

This copies the audio and writes the conversation's current transcript version as a draft. The export goes in the audit log. An existing sample folder is never overwritten. Then, by hand:

1. Listen to the audio and fix `reference_transcript.txt`: wrong words, cut-off lines, missing speech. Follow [`golden/CONVENTIONS.md`](golden/CONVENTIONS.md) (scripts, numbers as digits, glossary spellings, fillers, `[unclear]`, overlapping lines).
2. Fix `reference_turns.tsv`: real turn boundaries, and one label per real person on each track.
3. In `meta.json`, set `language` (`hi`, `en`, `hinglish`, `bn`), add notes, and set `"reference_status": "verified"`.

None of a sample is in git: audio, transcripts and turns are meeting content. The golden data is stored on Eko's server and copied with `make eval-sync` (see `golden/README.md`). `meta.json` pins each audio file by checksum, and its format is in `golden/asr/meta.schema.json`.

## Search: `python -m smriti_eval qa`

Questions in `golden/qa/<id>.json` (format: `golden/qa/question.schema.json`) name the segments that answer them. Each runs through the real search (`GET /search`'s ranking, embeddings and permissions) as its `as_user`. The runner reports, per question and on average:

| Metric | Meaning |
|---|---|
| `recall@5`, `recall@10` | share of the expected segments inside the top 5 / 10 results |
| `MRR` | mean of 1 / rank of the first result holding an expected segment |

Results are saved as `results/qa/<UTC time>-<commit>.json` with the search and embedding settings. Draft questions are skipped unless `--include-drafts`. Segment ids change when a meeting is re-transcribed; each expected entry also keeps its meeting, time and text, so the right lines can be found again.
