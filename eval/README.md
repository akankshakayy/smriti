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
| `missed_speech_s` | seconds of reference speech with no ASR segment at all (dropped or skipped audio) |
| `der` | diarization error rate: (missed + false alarm + speaker confusion) / reference speaker time; 10 ms frames, no collar, best speaker mapping |
| `asr_rtf`, `diarization_rtf` | processing time / audio time (below 1 = faster than real time) |

The romanized form is deliberately lossy (vowel length, aspiration and medial "a" are ignored, so "launch" and "lunch" match). That keeps Hinglish spelling variety from counting as errors, at the cost of a few accidental matches. Both levels go through the same code for reference and hypothesis: `src/smriti_eval/normalize.py`.

Each run is saved as `results/asr/<UTC time>-<commit>.json`: the git commit (and whether the tree was dirty), every ASR/diarization setting, the per-sample metrics and the hypothesis text. `results/` is git-ignored because it holds meeting content.

## The golden set: `golden/asr/<sample>/`

```
meta.json                  id, title, language, meeting_type, reference_status, tracks + sha256
audio/mic.wav              one file per track (mic, system); checked by sha256
reference_transcript.txt   [mic 0:13.94-0:43.06] what was said, exactly as spoken
reference_turns.tsv        track <TAB> start <TAB> end <TAB> speaker   (seconds)
```

`reference_status` is `draft` or `verified`. Only verified samples are scored by default: a draft is the pipeline's own output, so scoring against it says nothing.

### Adding a sample from a recording in Smriti

```bash
make eval-draft CONVERSATION=<conversation id> SAMPLE=<name>
```

This copies the audio and writes the conversation's current transcript version as a draft. The export goes in the audit log. An existing sample folder is never overwritten. Then, by hand:

1. Listen to the audio and fix `reference_transcript.txt`: wrong words, cut-off lines, missing speech. Write each word in the script it was spoken in (Hindi in Devanagari, English in Roman).
2. Fix `reference_turns.tsv`: real turn boundaries, and one label per real person on each track.
3. In `meta.json`, set `language` (`hi`, `en`, `hinglish`), add notes, and set `"reference_status": "verified"`.

None of a sample is in git: audio, transcripts and turns are meeting content. The golden data is stored on Eko's server and copied with `make eval-sync` (see `golden/README.md`). `meta.json` pins each audio file by checksum, and its format is in `golden/asr/meta.schema.json`.

## Search: `python -m smriti_eval qa`

Questions in `golden/qa/<id>.json` (format: `golden/qa/question.schema.json`) name the segments that answer them. Each runs through the real search (`GET /search`'s ranking, embeddings and permissions) as its `as_user`. The runner reports, per question and on average:

| Metric | Meaning |
|---|---|
| `recall@5`, `recall@10` | share of the expected segments inside the top 5 / 10 results |
| `MRR` | mean of 1 / rank of the first result holding an expected segment |

Results are saved as `results/qa/<UTC time>-<commit>.json` with the search and embedding settings. Draft questions are skipped unless `--include-drafts`. Segment ids change when a meeting is re-transcribed; each expected entry also keeps its meeting, time and text, so the right lines can be found again.
