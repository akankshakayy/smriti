# Golden set: phone calls only (meeting clips deferred)

Date: 2026-11-25 · Branch: `docs/golden-phone-only` · Plan row: 4.2.2

## Done

- **Plan sheet** (`docs/Smriti_Project_Plan.xlsx`):
  - 4.2.2 is *In progress*.
  - Its note reads "Meeting clips deferred (owner decision, 25-Nov); golden set is phone calls only".
  - The stale blocker (golden-fetch login) is cleared, and its details say the meeting-clip tooling is ready but deferred.
  - The Decisions tab has a new 25-Nov-2026 row at the top (the list is newest first).
- **Coverage line in every eval report:** `smriti_eval.coverage` computes the line from the samples' `meta.json`. Draft samples don't count. Today it reads: "Golden set covers phone calls only (20 Sahayak calls). No meeting audio yet — results don't yet apply to online or in-room meetings." It appears in three places:
  - **Terminal:** printed before and after every suite (`asr`, `asr-turns`, `qa`, `answers`, `actions`, `all`).
  - **Result files:** stored as `golden_coverage` (counts plus the note) in every `eval/results/<suite>/…json`.
  - **Correction page:** shown on the index of `make golden-correct`, through the new `/api/coverage`.

  The line goes away by itself once an online or in-room sample is in the set.
- **Performance page:** there is no page by that name in the repo. Smriti's web app has no eval or performance view, and the admin Status page doesn't show eval results. The only eval pages are the terminal output and result files, plus the correction page, and all of them now carry the line.
- **Docs:** `eval/README.md` and `CLAUDE.md` describe the deferral and the line.
- **Tests:** `eval/tests/test_coverage.py` covers the exact line, drafts not counting, the line going once a meeting clip exists, non-Sahayak calls and an empty set. `test_correct.py` covers the endpoint. All tests use synthetic data.

## Not done

- **CONVENTIONS.md** (reference-writing rules, a panel on the correction page, number normalization, `[unclear]` excluded from WER): the prompt that describes it never reached this session or any earlier one I can find. It waits for that prompt.

## Checks

`make lint`, `make test-integration`, `make web-test` and `make web-build` were run through a stop-on-failure script before the merge.
