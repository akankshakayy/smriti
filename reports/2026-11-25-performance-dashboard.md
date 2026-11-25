# Performance dashboard and per-meeting metrics (plans 16.2, 16.3, 16.7), 2026-11-25

Branch: `feat/performance-dashboard`. Admins only, plus each meeting's owner for their own meeting. **Numbers only**: no meeting text, titles or error messages (error types only), so no break-glass is involved. Every read is audited.

## What you get

**The meeting page's "Metrics" tab** is visible to the meeting's owner only. Shared users get 403, strangers get 404, and admins get 404 here (they see the numbers in the dashboard instead).

| Area | Numbers |
|---|---|
| Audio | duration, tracks, source (desktop recorder / web recorder / file upload), file size |
| Transcription | provider and model, fallback and why, every provider tried, queue wait, time to transcribe, real-time factor (measured or from job time), words, lines, languages, speakers, word confidence available, WER / CER / missed speech per provider if the meeting is a verified golden sample |
| Screening | PII spans (by kind), instruction-like lines |
| AI steps | per step (summary, evaluator, action extraction, verification, follow-up, Q&A, long-meeting summaries, embeddings): calls, tokens in/out, latency, retries, failures, provider and model, cost |
| Cost | Sarvam (billed seconds × rate), Claude CLI (as it reports), on-prem compute seconds (× rate), total |
| Quality | evaluator verdicts, pass rate, verifier drops and drop reasons, action points and confirmed assignees, proposals confirmed / rejected / pending, human corrections (count and characters changed) |
| Timeline | upload finished → transcript ready → summary ready → action points ready |
| Pipeline | each stage's status, attempts, queue wait, run time |

**The admin dashboard** is at `/admin/performance` ("Performance" in the sidebar). It has a date filter (from/to plus 7/30/90-day presets, local days) and these sections:

- **Overview:** totals and charts per day (meetings, audio hours, AI tokens, failed jobs).
- **Speech recognition:** per provider and model, fallback reasons, audio sources, screening totals.
- **AI calls:** per provider/model, per step and per prompt version, with p95 latency, errors and cost.
- **Quality:** verdicts, pass rate, verifier drops, assignees, proposals, corrections.
- **Pipeline health:** failure rate, retries, run times and error types per stage; the queue now; the slowest stages.
- **Cost:** total, per meeting, per audio hour, per day (chart) and per month, the Sarvam credit meter, and which rates are not set.
- **Meetings:** one row per meeting by short id (no titles), with a button that opens its full metrics.
- **Eval results over time** for ASR, search, summaries, action points and Q&A:
  - a chart per suite with providers side by side (Sarvam, Whisper, and Indic-Transcribe once it is scored), plus the latest run per provider with model and prompt versions;
  - the golden-coverage line;
  - "No verified golden data yet" where nothing verified exists (summaries have no golden set; Q&A has run on drafts only);
  - an "Import eval results" button for result files.

## What was missing and is now collected (migration 0035)

- `llm_snapshots.cost_usd`: Claude CLI's `total_cost_usd` per call (NULL on premises).
- `jobs.first_started_at`: queue wait is measured to the first claim, so it survives retries.
- `audio_tracks.capture`:
  - recorder / web / upload;
  - chunk finalize takes `client` (`web` by default; the desktop app will send `recorder`);
  - older tracks were filled in from their file name.
- `transcription_runs`: one row per raw version, written by `transcribe` in its transaction. It holds audio length, recognition time per track and in total (including failed providers before it), languages, and billed seconds. Providers tried are stored with reasons only, never error text. `python -m smriti_worker backfill-metrics` fills older versions from their raw output (recognition time unknown there, so their real-time factor comes from the job time and is labelled so).
- `eval_runs`: `make eval` results stored as numbers only. Questions, references, hypotheses and claims are dropped; sample ids and the meeting a sample was drafted from are kept. Results get in three ways: `make eval` stores them itself (and never fails if it can't), `python -m smriti_backend.cli eval-import <files>`, or the dashboard's import button. The ASR suite now records each sample's `conversation_id`.
- New settings `SARVAM_USD_PER_AUDIO_HOUR` and `ONPREM_USD_PER_COMPUTE_HOUR` (in `.env.example`). An unset rate counts as $0 and is named on screen. On-prem compute = local ASR time + diarization time + on-prem LLM call time.

## Choices and limits

- **Cost by day:** counted where it was spent (snapshots, transcription runs, diarization jobs), not by meeting date. Per-meeting cost includes re-transcriptions.
- **Q&A per meeting:** only calls scoped to that meeting count. Cross-meeting questions appear in the dashboard's totals by step.
- **Summary drops:** the summary's own validation drops live in its Storage provenance file, so they are not counted. "Dropped by the verifier" covers action extraction and follow-up; the summary evaluator's "unsupported" verdicts are shown separately.
- **Phone layout fix:** the existing phone sidebar made admin pages scroll sideways, and the extra nav link made it worse. One CSS rule (`.shell > * { min-width: 0 }`) fixed it, checked at 390 px.
- **Chart colours:** `--chart-1..3` were checked with the dataviz palette validator in both themes (lightness, chroma, colour-blind separation, contrast: all pass).

## Tests

- **Backend integration** (`test_performance_metrics.py`):
  - every per-meeting number on a seeded meeting;
  - no seeded meeting text, title, error message or question appears in any response;
  - owner-only access (viewer 403, stranger 404, admin 404 on the meeting route; admin dashboard 200, member 403);
  - dashboard totals, series, LLM groups, pipeline health and the 400-day limit;
  - eval import keeps numbers only, is idempotent, and links golden scores to the meeting;
  - capture is recorded for chunked recordings.
- **Job queue:** the first claim is kept across retries.
- **Worker** (`test_transcription_metrics.py`): `transcribe` writes the run; backfill fills older versions without error text, is idempotent, and skips unreadable files.
- **Unit tests:**
  - cost reaches the snapshot (Claude CLI and gateway);
  - cost arithmetic and missing rates;
  - steps and drop reasons;
  - local-day windows and p95;
  - eval sanitizing.
- **Meeting deletion tests** still pass: the new table cascades.
- **Web:** `MeetingMetrics.test.tsx` and `AdminPerformancePage.test.tsx` (sections, eval charts with "No verified golden data yet", date filter, opening a meeting).
- **Visual check:** screenshots of the dashboard (light, dark, 390 px) and the Metrics tab (light, dark) against a mocked API. Fixed afterwards: chart size, clipped tables, duplicate axis labels and the phone overflow.
- **Migration 0035:** up → down → up on a scratch database.
- `make lint`, `make test-integration`, `make web-test` and `make web-build` were run through a stop-on-failure script before the merge.

## Plan and tracker

16.2, 16.3 and 16.7 are Done (started and finished 2026-11-25). `make tracker-check` passed: 223 rows, 0 warnings. Section 5 checklist on rows 16.2, 16.3 and 16.7:

- status is Done, with start and due dates;
- blocker is None;
- Friday Win is filled;
- Reviewer is N/A;
- Review Result is blank.

## After deploying

Run `backfill-metrics` once on the server so older meetings get their audio length, then import eval result files from the dashboard. Set the two cost rates if you want dollar figures for Sarvam and on-prem time.
