# 10.59: voice diagnosis made safe to run again (memory) — 2026-12-14

Plan task **10.59** (still Blocked on labelled speech for 2/12/26). This is the follow-up the
10.59 report named after the 11-Dec outage: "before the diagnosis runs again, it must load one
model at a time and stay within the memory limit", and "store the summary as an `eval_runs` row".

## What changed (`worker/src/smriti_worker/voice_diag.py`)
- **One voice model in memory at a time.** Before, every model's embedder stayed referenced
  until the end of the run (it was kept for making the new version), so all six models were
  loaded together, next to the audio. Now each model is released (and garbage-collected) before
  the next loads; only its numbers are kept. The chosen model is loaded once more at the end to
  make the new speaker version.
- **One meeting's audio in memory at a time.** `voice_eval.load_meetings` gained
  `with_audio=False`; the diagnosis loads a meeting's tracks just before cutting its labelled
  bits and lets them go right after. Meetings with no labelled clean speech are not loaded at
  all. The bits are copies, so neither the joined speech nor the whole tracks stay referenced.
  (`voice_eval` itself is unchanged: it still loads with audio.)
- **Memory logged:** each `VOICE DIAG MODEL` line, `TRUTH` and `DONE` carry `rss_mb` and
  `peak_mb` (numbers only), so the next run shows how close it comes to the 2 GB limit.
- **Numbers kept:** every run is stored as an `eval_runs` row, suite `voice_diagnosis` (truth
  counts, each model's speed and memory, each variant's EER / top-1 / cross-fitted coverage
  and wrong rate, the chosen combination's bars, whether a version was made). Numbers only:
  no names, ids, titles or text. The run's last lines no longer depend on the server log's
  2,000-line window.

`voice_diag` stays **switched off** on the server (`OPS_VOICE_DIAG_MEETINGS` empty, r0050): this
change makes the next run safer; it does not start one.

## Tests
- New `test_one_model_in_memory_at_a_time_and_numbers_stored`
  (`backend/tests/integration/test_voice_diag.py`): no earlier model is alive when the next is
  loaded; the load order is cohort, each model once, then the chosen one; the `eval_runs` row
  holds the summary's numbers and no ids or titles. The existing end-to-end test still passes.
- Merge gate: `make lint`, `make test-integration`, `make web-test`, `make web-build` (see the
  merge commit).

## Still blocked (unchanged)
- **Akanksha:** label 20–30 minutes of 2/12/26 in labelling mode
  (`/conversations/<id>/label`), covering several enrolled people, or confirm names in the
  speaker editor. Then set `OPS_VOICE_DIAG_MEETINGS` again and deploy; the next start-up queues
  the diagnosis.
- Not measured here: the real peak on the server (no model files or meeting audio on this
  machine). The first run's `peak_mb` lines will show it.

## Tracker
10.59 notes now list this report; status unchanged (Blocked → In Progress in the tracker, blocker
named). `make tracker-check`: see below. Manual section 5 checklist on the 10.59 row (project
name, priority, status, dates by status, Friday Win, named blocker, reviewer N/A): passed.
