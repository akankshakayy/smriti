# 10.36–10.37 Voice matching and transcript precision (04 Dec)

Requirements added 04-Dec. The rule behind both tasks: **unknown is better than wrong**.
There is no meeting content in this report.

| Task | Branch | Merged |
|---|---|---|
| 10.36 Suggest a speaker's name only when the match is clear, else Unknown with the reason | `feat/clear-voice-matching` | 04-Dec |
| 10.37 Unclear lines: per-line confidence, [unclear], kept out of evidence and voice matching | `feat/unclear-lines` | 04-Dec |

## 10.36 Clear voice matching (`speaker_id.decision`)

- A name is suggested only when **all** of these hold:
  - at least `SPEAKER_MATCH_MIN_SPEECH` (10 s) of **clean** speech;
  - the best enrolled candidate is at or above `SPEAKER_MATCH_THRESHOLD`;
  - that candidate leads the second-best by `SPEAKER_MATCH_MARGIN` (0.1);
  - sub-segments of `SPEAKER_MATCH_PIECE_SECONDS`, matched one by one, agree on that person
    for `SPEAKER_MATCH_CONSISTENCY` of the speech.
- **Clean speech** leaves out low-audio lines, lines that overlap another speaker on the same
  track, and (since 10.37) lines the recognizer was unsure of.
- When no name is suggested, the speaker is Unknown with a reason: not enough speech, too
  faint, not enrolled, "could be A or B", or "mixed voices, please split".
- Every speaker the run looks at gets a `speaker_match_results` row (migration 0052) with
  numbers and user ids only. The speaker editor shows the newest reason and score.
- Tests: `backend/tests/test_speaker_decision.py`, `backend/tests/integration/test_speaker_id.py`.

## 10.37 Unclear lines (`conversations/clarity.py`)

- **Line confidence** is stored once, when the raw version is written:
  `transcript_segments.confidence` (migration 0053) = exp of the tokens' mean
  log-probability, i.e. the geometric mean of their probabilities. Raw rows are never
  changed afterwards (rule 2), and diarized lines read their raw line's confidence.
  - **Whisper:** from its own `avg_logprob`.
  - **Indic-Transcribe:** `candidates.indic.scored_transcribe` repeats the pinned wrapper's
    steps (features, prompt, greedy `generate`) and asks for the scores;
    `compute_transition_scores` gives each text token's log-probability. If anything
    fails, the plain call runs, the line gets no confidence, and one warning is logged.
    The worker sends `avg_logprob` per segment, in both the batch and the live path.
  - **Sarvam and older meetings:** no confidence, so they are judged by audio level only.
- **A line is unclear** when:
  - its confidence is below `UNCLEAR_LINE_CONFIDENCE` (0.5, [decide]): reason `low_confidence`;
  - or its level is below `LOW_AUDIO_DBFS` (−40 dBFS): reason `low_audio`.

  A line a person corrected is never unclear.
- **Transcript:** the segments API adds `line_confidence`, `unclear` and `unclear_reason`
  and leaves the text unchanged. The web transcript shows "[unclear]". A "Show what the
  model heard (N unclear lines)" toggle reveals the model's text, marked "model heard".
- **Never evidence:**
  - Summaries, action point extraction and follow-up show the LLM "[unclear]" in place of
    the text, and drop citations to unclear lines. `load_transcript` (Q&A, hierarchy) does
    the same.
  - Voice matching leaves low-confidence lines out of clean speech (`unclear_seconds`).
- **Tests:**
  - `worker/tests/test_line_confidence.py`: token probabilities through the windowed
    transcriber, the worker result and ingest.
  - `backend/tests/test_unclear_evidence.py` and `worker/tests/test_summarize_units.py`:
    unclear lines cannot be cited.
  - `backend/tests/integration/test_indic_worker.py`: worker → stored confidence →
    `[unclear]` in the API → cleared by a correction; low audio → `low_audio`.
  - `web/src/components/Transcript.test.tsx`: the "[unclear]" toggle.

### Open points

- `scored_transcribe` follows the pinned Indic-Transcribe revision's internals
  (`_features`, `_load`, `MODES`, the tokenizer's `encode_prompt` /
  `strip_prompt_and_trim`). It was checked against stand-ins here, because the model lives
  on the R730 host. After the next deploy, check the worker log for the
  "token probabilities unavailable" warning. If it appears, lines are still transcribed,
  just without a confidence.
- The 0.5 threshold is a [decide] value. Calibrating it against the golden calls (how often
  a misheard line falls below it, and how often a correct one does) is a follow-up for
  10.38/10.39.
- Search chunks still index unclear lines' text. Q&A citations go through `load_transcript`
  only when a meeting is given, so search-based Q&A can still cite an unclear line. This is
  left for a follow-up.

## Checks

Each branch was merged after `make lint`, `make test-integration`, `make web-test` and
`make web-build` all passed, run through the stop-on-first-failure gate. Migrations 0052 and
0053 go up and down cleanly on a scratch database.

Tracker: rows 10.36 and 10.37 pass the manual's section 5 checklist (status Done, both
dates, Friday Win, named blocker "None", reviewer N/A until one is named), and
`make tracker-check` passes.
