# Reference-writing conventions and how the scorer applies them

Date: 2026-11-25 · Branch: `feat/golden-conventions` · Plan row: 4.2

## Done

- **`eval/golden/CONVENTIONS.md`** holds the rules:
  - English in Latin script, Hindi in Devanagari.
  - Numbers as digits.
  - Eko terms as in the glossary (SBY, JDY, JJBY, CSP, RM); other names as heard.
  - Fillers are written.
  - `[unclear]` for words you can't make out.
  - Overlapping speech goes on separate lines, each with its own times.

  It also explains how the scorer reads numbers and gives made-up examples. It is tracked in git through a `.gitignore` exception, and a test checks that it stays tracked.
- **Correction page:** a collapsible "How to write a reference" panel on every page. It reads the same file through `/api/conventions` and shows it as text only, never as HTML. I checked it in a headless browser with no console errors.
- **Numbers** (`smriti_eval/numbers.py`): number words in Devanagari, Roman Hindi and English become digits. This happens to the reference and the recognizer's output alike, at every normalization level.
  - A run of number words is one number: "दो सौ पांच" and "two hundred five" are 205, "1 crore 20 lakh" is 12000000, "twenty five" is 25.
  - Neighbouring numbers stay separate: "दो तीन दिन" becomes "2 3 दिन".
  - "2,50,000" is one number.
  - Digits no longer go through the phonetic key, which used to fold "100" into "10".
  - Roman words that are also ordinary words are left alone: "so", "sat", "saath", "che". "do" counts as 2 only before sau, hazaar, lakh or crore.
  - Fractions (डेढ़, ढाई) are not converted.
- **`[unclear]`** (`normalize.words` and `metrics.align`): each span becomes one marker in the reference. The marker matches any run of the output's words at no cost; when there's a tie, the alignment takes the fewest words. The marker and the words it took are left out of WER, cpWER and CER.
  - Results report `unclear_spans` and `unclear_excluded_words`, and the printed run shows a line with both.
  - Errors outside the span still count.
  - References without `[unclear]` are scored exactly as before, by the same fast path.
- **Tests:** `eval/tests/test_reference_conventions.py` covers numbers in every script, runs, separation, everyday words and 100 vs 1000. It also checks that `[unclear]` takes only the words aligned to it, never hides other errors, and is handled the same way in CER and cpWER, plus a full scorer run. `test_correct.py` covers the panel endpoint and that the file is tracked.
- **Docs:** `eval/README.md`, `eval/golden/README.md`, `CLAUDE.md`.
- **Plan sheet:** row 4.2's details now describe the conventions and the scorer changes. I didn't add a row: the phase formula counts exactly 9 rows.

## Not done here

- **`docs/Task_Tracker.xlsx`:** not on `main` yet. Another session is building it (`feat/task-tracker`), and it is generated from the plan sheet with `make tracker`, never edited by hand. I told that session to run `make tracker` after taking this merge, so the 4.2 change reaches the tracker.

## Checks

`make lint`, `make test-integration`, `make web-test` and `make web-build` were run through a stop-on-failure script before the merge.
