# Summary model bake-off (plan 0.2.4)

Meeting copies and results live here, git-ignored (they hold meeting text), never
deployed or committed.

1. `make db-scratch-setup` once (the scratch Postgres role; plan 3.11).
2. `make bakeoff-fetch` (your own login, password asked): the newest meeting you own
   with a Claude summary and action points, into `<meeting id>/`. Stops if the
   transcript changed after Claude's summary.
3. On the R730: Ollama alias `smriti-bakeoff-gpt-oss-20b` (num_ctx 32768) and
   `~/bakeoff/sarvam_serve.sh` (llama.cpp on 127.0.0.1:18090); an SSH tunnel brings
   them to 127.0.0.1:11435 and 127.0.0.1:18090 here; `~/bakeoff/memwatch.sh` records
   peak memory into `host-<model>.json`.
4. `uv run python -m smriti_eval bakeoff-run <id> --model gpt-oss-20b` (then
   `sarvam-30b`): the production stage functions on the scratch database
   `<POSTGRES_DB>_bakeoff` as the scratch role (the dev database is dumped first).
5. `make bakeoff-report MEETING=<id>`: `report.md` / `report.json` (numbers only) and
   `review.html`; `make bakeoff-review MEETING=<id>` serves it on 127.0.0.1:8767.
