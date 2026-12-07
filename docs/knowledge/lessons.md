# Lessons learned

## 2026-11-27 — Faster is not usable if the words change
- What happened: int8 (and an int8 ONNX encoder) made Indic-Transcribe 25-30% faster on CPU, but the shrunk models loop: WER 0.6-1.6 against the float32 output, thousands of repeated words.
- Root cause: per-tensor dynamic int8 of the encoder/decoder linear layers is too coarse for this model.
- How it was fixed: measured agreement with float32 on all 20 golden calls before recommending anything; float32 stays the CPU baseline.
- How to prevent it next time: never report a speed-up of a shrunk model without its agreement (WER vs the full-precision output) and a repetition count.
- Promote to rule? no (already the eval gate's spirit)

## 2026-11-27 — Never symlink node_modules into a worktree
- What happened: a `web/node_modules` symlink was created in a worktree again (caught and removed before any `npm ci`).
- Root cause: habit from quick local checks.
- How it was fixed: removed the link; `npm ci` in the worktree.
- How to prevent it next time: in a worktree, always `npm ci` (already in the dev-machine memory).
- Promote to rule? no

## 2026-12-04 — A tracker note pointed at a report that did not exist yet
- What happened: 10.36 was marked Done with `reports/2026-12-04-voice-matching-precision.md` in its notes, but the report was never written or merged; it was only found while closing 10.37.
- Root cause: the report path was added to the text file before the report itself, and the merge gate does not check that report paths in tracker notes exist.
- How it was fixed: one report covering 10.36 and 10.37 was written and merged with 10.37.
- How to prevent it next time: write the report in the same commit that marks the task Done; a `make tracker-check` rule could flag `reports/…` paths in notes that are missing on disk.
- Promote to rule? no (propose the tracker-check rule as a small task instead)

## 2026-12-07 — A bake-off script dropped the local development database
- What happened: the first version of `smriti_eval.bakeoff_run.recreate_database()` (0.2.4) ran `DROP DATABASE … WITH (FORCE)` on the local dev database `smriti` instead of the scratch `smriti_bakeoff`. The local dev data (test users and test meetings) is lost; there was no local dump. The schema was restored with `make migrate` from `main`. The live server was never touched (only the laptop's Postgres on 5433 is reachable).
- Root cause: `get_settings()` is `lru_cache`d and had already been read with the dev database name before `configure()` changed `POSTGRES_DB`, and the drop trusted that cached name.
- How it was fixed: `scratch_settings()` clears the settings, engine, session, storage and gateway caches, reads settings afresh and refuses any database not ending in `_bakeoff` (and storage outside the scratch folder) before anything is dropped, created or written; `eval/tests/test_bakeoff.py` checks the refusal.
- How to prevent it next time: any script that drops, recreates or bulk-writes a database checks the target name itself, right before the statement, against an explicit scratch pattern; never trust cached settings after changing the environment. Keep a local `pg_dump` of the dev database before running new scripts against Postgres.
- Promote to rule? yes: "destructive database statements only behind an explicit name check"
