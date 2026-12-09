# 0.2.4 Summary model bake-off: Claude vs Sarvam-30B vs gpt-oss-20b (in progress)

Status 09-Dec: tooling, models and trial runs done; **waiting for the meeting fetch**
(`make bakeoff-fetch`, needs Akanksha's login). No change to the live pipeline.

Paused on 07-Dec when the first version of the runner dropped the local dev database
(see `reports/2026-12-09-db-guards.md`, plan 3.11); the runner now builds its own
Settings, works only on `<POSTGRES_DB>_bakeoff` as the scratch Postgres role (which
cannot connect to the dev database) through `ops.db_guard`, and dumps the dev
database before recreating its scratch copy.

## Set-up

| | gpt-oss-20b | Sarvam-30B |
|---|---|---|
| Licence | Apache-2.0 (+ gpt-oss usage policy) | Apache-2.0 |
| Weights | Ollama `gpt-oss:20b`, MXFP4, 13.8 GB | `sarvamai/sarvam-30b-gguf` @ 54e15edbbcb1, Q4_K_M, 6 shards, 19.6 GB (SHA-256 checked); base model `sarvamai/sarvam-30b` @ 2784c524a2f2 |
| Server on the R730 | Ollama 0.40.13, alias `smriti-bakeoff-gpt-oss-20b`, num_ctx 32768 | llama.cpp v1.1.1 (1579b025), `llama-server`, 20 threads, 3 slots × 32k, 127.0.0.1 only |
| Load time (cold) | 237 s | 174 s |
| Peak memory (trial run) | 14.3 GB | 31.4 GB |
| Generation speed | ~5.5 tokens/s | ~9–10 tokens/s |
| Reasoning before the answer | yes | yes, long (~500 tokens even for a one-line reply) |

Host: 2× Xeon E5-2650 v3 (40 threads, AVX2, no GPU), 125 GB RAM, shared with the
live Indic worker, the LLM relay's Ollama and another user's Ollama; both models fit
together (57 GB still available with both loaded).

The pipeline: the worker's own stage functions with the pinned production prompts
(`summary.extract@6`, `summary.merge@4`, `actions.extract`), the same separate checks as
production (`summary.evaluate`, `actions.verify` with Claude haiku, allowed only for the
fetched meeting's id for the run). Claude's production summary and action points are
reused as they are, never re-run; the fetch stops if the transcript changed since.

## Trial on a synthetic 4-line meeting (pipeline check only, not the result)

| | gpt-oss-20b | Sarvam-30B |
|---|---|---|
| summarize | 103 s | 264 s |
| evaluate (haiku) | 6 s | 5 s |
| extract actions + verify | 101 s | 307 s |
| open-model tokens in / out | 1637 / 1449 | 1609 / 4952 |
| valid JSON | 2/2 | 2/2 |
| pass rate | 1.0 | 1.0 |
| action points kept | 2 | 2 |

Sarvam writes about 3× as many tokens (its reasoning), so on a real meeting it is
expected to take hours on this CPU; that is part of the result, not a reason to stop.

## Blind review page

`make bakeoff-report MEETING=<id>` then `make bakeoff-review MEETING=<id>` and open
http://127.0.0.1:8767/review.html (local only, git-ignored). A / B / C in a random order
fixed per meeting, the items a person would see (evaluator-unsupported hidden, as in
production), every citation jumps to its transcript line, correct / partly / wrong per
item kept in the browser (Download marks), Reveal at the end. Checked in a real browser
(Chromium): three columns, citations highlight their lines, marks survive a reload,
Reveal works, no script errors.

## Next

1. Akanksha: `cd /home/cat/Smriti && make bakeoff-fetch` (password asked).
2. Run both models on the meeting, `make bakeoff-report`, fill in the numbers here.
3. Blind review by Akanksha; Reveal; decision.
