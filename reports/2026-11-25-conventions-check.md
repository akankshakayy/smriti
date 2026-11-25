# Reference conventions: checked, already in place (2026-11-25)

Plan row: 4.2

The request (CONVENTIONS.md, a collapsible panel on the correction page, a scorer that applies the rules, tests) was built and merged earlier today in `feat/golden-conventions` (commit `37279f8`, report `reports/2026-11-25-golden-conventions.md`). This check compared the existing work with each requested rule. No code or doc changes were needed.

| Requested | Where it is |
|---|---|
| English in Latin script, Hindi in Devanagari | `eval/golden/CONVENTIONS.md`, rule "Script" |
| Numbers as digits; number words in both scripts (तीन, teen, three) become digits on both sides | CONVENTIONS.md; `eval/src/smriti_eval/numbers.py`, `normalize.py` |
| Eko terms as in the glossary (SBY, JDY, JJBY, CSP, RM); unknown names as heard | CONVENTIONS.md |
| Fillers written ("हाँ", "hmm", "अच्छा", "ok") | CONVENTIONS.md |
| `[unclear]` and the aligned hypothesis words left out of WER, with the count reported | CONVENTIONS.md; `metrics.py` (also CER and cpWER); `unclear_excluded_words` in the eval report |
| Overlapping speech: each speaker's line with its own times | CONVENTIONS.md; the turns format allows overlap |
| Collapsible panel on the correction page | `correct_page.html` (`<details id="conventions">`, read from CONVENTIONS.md by `correct.py`) |
| Tests | `eval/tests/test_reference_conventions.py` (number normalization in both scripts, runs of number words, neighbouring numbers, everyday words left alone, `[unclear]` alignment, CER, cpWER, the excluded-word count in a run) and `test_correct.py` (panel). 41 passed today |

## Changed

- The tracker notes for 4.2 now cite the conventions report (`docs/task_tracker_text.toml`, `make tracker`).
- The plan sheet's 4.2 Details already described the conventions (added 25-Nov), so it was left as is.

## Checks

- `make tracker` and `make tracker-check` passed: 223 rows, 0 errors, 0 warnings.
- Section 5 checklist on row 4.2:
  - status is In Progress, with start and due dates;
  - blocker is None;
  - Friday Win is filled;
  - Reviewer is N/A;
  - Review Result is blank.

  4.2 stays In Progress: the references still need typing and verifying by ear (4.2.1, 4.2.2).
- `make lint`, `make test-integration`, `make web-test` and `make web-build` were run through a stop-on-failure script before the merge.
