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

(filled in after the deployment)
