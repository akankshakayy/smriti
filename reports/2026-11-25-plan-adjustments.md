# Plan adjustments after the re-baseline (2026-11-25)

Four changes to `docs/Smriti_Project_Plan.xlsx`, the tracker and CLAUDE.md. Nothing else changed.

1. **16.3 no longer depends on 4.7.** 4.4 (tuning) moves to 7–9 Dec and 4.7 (default settings and eval gate) to 10–11 Dec, after 4.2 (due 4-Dec) and alongside 4.13. 16.3 stays on 3–4 Dec. 9.3, which depends on 4.7, is due 5-Jan, so it is still valid.
2. **4.14 now depends on 4.13 and 4.17.** The licence has to be cleared before Indic-Transcribe is switched on for real meetings. 4.17 (licence review) moves from 24–29 Dec to **30-Nov – 8-Dec**, so 4.14 (9–10 Dec) and 4.16 (10–11 Dec) keep their pre-pilot dates. 4.13 (7–9 Dec) is still an evaluation that doesn't wait for 4.17. 4.17 still needs a named Legal reviewer to make 8-Dec.
3. **16.7 scope (Details):** "Per-meeting metrics and admin performance dashboard: transcription time, real-time factor, cost, words, speakers, provider, fallbacks, LLM calls/tokens/latency per stage, quality checks, eval results over time". Its "confirm what the dashboard should show" blocker is cleared, and the tracker notes repeat the scope.
4. **CLAUDE.md (task tracker section):** new rule that planned dates are deadlines, not start gates. A task may start early once its dependencies are done, and actual dates are recorded when the work happens. Finishing early needs no re-dating, and tests, eval gates and reviews are never skipped.

## Checks

- Every open task is due on or after everything it depends on. A script checked the whole plan.
- `make tracker` and `make tracker-check` passed: 223 rows, 0 errors, 0 warnings. Friday Wins were recalculated: Fri 2026-12-11 for 4.4, 4.7, 4.14, 4.16 and 4.17; Fri 2026-12-04 for 16.3 and 16.7.
- Section 5 checklist on rows 4.4, 4.7, 4.14, 4.17, 16.3 and 16.7:
  - status is To Be Started, with a future start and a due date;
  - blockers are named or None;
  - Friday Win is filled;
  - Reviewer is N/A;
  - Review Result is blank.
- `make lint`, `make test-integration`, `make web-test` and `make web-build` were run through a stop-on-failure script before the merge.
