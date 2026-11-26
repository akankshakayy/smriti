# Costs in rupees, server backfill and eval import (plan 16.7 follow-up), 2026-11-25

## Done

- **Costs in ₹** on the dashboard and the meeting Metrics tab:
  - `SARVAM_INR_PER_AUDIO_HOUR` = 30 (set in `eko-deploy.toml` and `.env.example`). Sarvam cost = billed audio seconds × ₹30/hour.
  - `ONPREM_INR_PER_COMPUTE_HOUR` is left unset, so on-prem cost shows compute time (local ASR + diarization + on-prem LLM time) instead of rupees, and no "rate not set" warning appears for it.
  - `USD_TO_INR` = 88 converts Claude CLI's `total_cost_usd`. **88 is my placeholder: please confirm the rate you want.** The result is labelled "API-equivalent estimate (subscription — not actually charged)". It is shown separately (per step, per model and prompt version, per month) and is **never added to the total**. "Total charged" is Sarvam plus on-prem only.
  - The USD rate settings from earlier today are replaced by these.
- **Backfill on the server:** the server login has no Docker access, so the app now runs `backfill_runs` itself at every start, in the background (versions already filled are skipped; a failure is logged and never stops the app).
- **Eval import and dashboard check:** `scripts/server_admin.py` (`import-evals`, `summary`, `all`) logs in as the admin through the API, asking for the password hidden, and never prints tokens. The server reduces eval files to numbers before storing them. The summary prints counts only.

## Tests

- **Backend unit tests:** rupee arithmetic; the Claude estimate is kept out of the total; a missing `USD_TO_INR` is named; the startup backfill never raises.
- **Integration tests:** rupee figures per meeting, step and model, and on the dashboard.
- **Web tests:** ₹ formatting, the estimate label, and compute time shown when there is no on-prem rate.
- **Checks before the merge:** `make lint`, `make test-integration`, `make web-test` and `make web-build`, through a stop-on-failure script.
- **Tracker:** plan row 16.7 Notes updated; `make tracker-check` passed (223 rows, 0 warnings).

## Server results

Checked on 2026-11-26 with `scripts/server_admin.py all`, on release **r0007** (live since 2026-11-25 18:46; `/api/health` 200 throughout, no errors in the logs).

- **Eval import:** 4 result files stored (suites answers, asr, qa). Each has 0 verified samples, because no golden reference has been corrected yet, so none of them produces a score.
- **Dashboard (2026-10-01 to 2026-11-26):** 4 meetings (3 uploaded, 1 recorded on the web), 0.21 h of audio, 1,147 words. 5 AI calls, 0 failed. Summary verdicts: 3 supported, 1 partial, 0 unsupported.
- **Costs:** charged ₹0.0. Sarvam billed 0.00 h this month, of a 300 h budget. On-prem compute is 0.06 h, shown as time because `ONPREM_INR_PER_COMPUTE_HOUR` is unset. The Claude CLI API-equivalent estimate is ₹2.45 ($0.0278, at the placeholder `USD_TO_INR` = 88), shown separately and not added to the total.
- **Startup backfill worked:** transcription numbers are present for the one meeting with a transcript (faster-whisper `small`, 0.21 h). Its real-time factor is 4.2, meaning recognition took about 4 times the audio's length on the container's CPU.
- **Points to follow up (not changed in this task):**
  - Sarvam fell back once, with reason `credits_exhausted`, so the only transcript came from Whisper (`small`). Top up the Sarvam credits, then re-transcribe that meeting with Sarvam.
  - 8 of 9 `transcribe` jobs failed. These are most likely meetings refused by rule 1, because they are not in `CLOUD_ALLOWED_RECORDINGS`, plus the earlier missing credits. Check them on the Status page before adding ids.
  - Average upload→transcript is about 3.3 h. This reflects those waits and retries, not processing speed.
  - The `USD_TO_INR` rate of 88 is still unconfirmed.
