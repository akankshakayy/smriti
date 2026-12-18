# 10.60 — Voice evals with their models on the R730 host

Date: 2026-12-18 · Plan task 10.60 (new row, after 10.59) · Branch `feat/voice-host`

## What was asked

Run `voice_diag` and the speaker-identification bake-off on the R730 host (like the
pyannote runner), never in the 2 GB app container, so heavy models can never affect the
live app; report peak memory per model. The "bake-off" is read as `voice_eval`, the
10.43–10.46 open-set eval with its model comparison.

## What changed

**The app plans and scores; the R730 embeds.**

- `voice_diag` and `voice_eval` are now light app stages. They only **plan**: times
  only (track ids and `[track, start_ms, end_ms]` spans, model names, thresholds). They
  load no model and no audio. Each queues one `voice_embed` job. The app worker never
  claims that stage (it is paused like the remote stages), and both stages left
  `HEAVY_STAGES`.
- **R730 runner** (`python -m smriti_worker voice-host`; user service
  `smriti-voice-host`; `scripts/voice_host_host.py` token / configure / install /
  status / logs / progress):
  - Claims with its own service token (scope `voice`, `VOICE_HOST_TOKEN`) on
    `/worker/voice/*`, and fetches each track it needs while holding the lease.
  - Decodes each track once to a memory-mapped array, then runs **each model in its
    own spawned process**. That process's `ru_maxrss` is the model's peak memory,
    reported with load time, file size, threads and real-time factor.
  - Runs the batch diarizer sweep the same way.
  - Drops faint spans by index and posts embeddings, numbers and metrics.
  - The service runs with `MemoryMax=40G` and `Nice=10`, so a model cannot take the
    host down either.
- **Scoring** (`voice_score`, app worker, numpy only) reads the parts once, deletes
  them in the same transaction, and computes exactly the old numbers: the 10.59
  variants, the chosen new speaker version and its `eval_runs` row; 10.43–10.46
  matching, open set, speaker count and models. The host's peak memory now sits next
  to each model's numbers (`eval_runs` `model.<name>.peak_mb`, `VOICE EVAL MODEL` /
  `VOICE DIAG MODEL` lines).
- `speaker_version.run` accepts embeddings from outside (`embedded=`), so the new
  speaker version of 2/12/26 is made from the host's vectors with the same production
  decision.

**Temporary embeddings: the conditions set on 18-Dec, as built**

| Condition | How |
|---|---|
| Never stored; sealed with a separate key | AES-256-GCM with `VOICE_EMBED_KEY`, refused if equal to `VOICEPRINT_KEY` or not 32 bytes. Job id and part name are associated data. Kept only in Storage under `voice-embed/<job id>/`; the job row lists part names only. |
| Held only until the scoring stage reads them | `read_parts` unseals into memory and deletes the folder in `finally`, in the scoring transaction. |
| Deleted on failure / cancel | `fail` deletes at once; `purge_stale` (worker loop, every minute) deletes for failed or cancelled jobs, and for finished ones whose scoring ended. |
| Deleted at start-up | `on_startup` at worker start: every unfinished voice job is stopped and every folder deleted (audited). |
| Deleted with a meeting | `delete_meeting` stops every voice job whose meetings include it and deletes their folders after commit. |
| Hard expiry, 24 h | `VOICE_EMBED_MAX_HOURS` (24, at most 24) from queueing, whatever the state. The heartbeat tells the host to stop, posts get 410, and `purge_stale` fails the job and deletes. |
| Only the runner's scoped token posts them | `/worker/voice/*` needs scope `voice`; the Indic worker's token gets 401 (audited). |
| Numbers only in logs | Audits carry counts and bytes; the host's progress file carries model names and numbers; `api.PartIn` refuses any non-number in features or metrics. |
| Only for scoring this job | Read once by its own `voice_score` job, then gone. |
| Guests never kept or compared across meetings | AS-norm's cohort is **public LibriSpeech voices only**. Other meetings' not-enrolled voices are no longer used (dropped from `voice_diag` "others" and `voice_eval`). |
| Documented | CLAUDE.md *Voice host*; the plan's Compliance Matrix tab, "Exceptions and temporary data" row 10.60; `docs/deployment.md`. |

## Tests

- `backend/tests/integration/test_voice_host.py`:
  - Token scope: the Indic token and no token get 401.
  - The claim holds times only, with no meeting, person or storage key; track fetch
    needs the lease.
  - Parts are numbers only (words refused); vector size is checked.
  - A sealed blob holds neither the vectors nor the JSON, and won't open under another
    job id or another key.
  - Database and logs hold no vectors.
  - Read once then deleted after scoring, after failure, after cancel, after the 24 h
    expiry (host told to stop, 410), at start-up, and with meeting deletion.
  - The key must be its own.
  - **The real runner over HTTP:** the production model in its own spawned process,
    peak memory reported, parts posted and then read and deleted.
- `test_voice_diag.py` and the voice_eval test in `test_speaker_id.py`:
  - The full plan → host (in-process) → score flow.
  - The app's plan and score fail the test if they load a model or compute a cohort.
- `worker/tests/test_voice_clips.py`: span arithmetic, faint spans by index, packing.

## Not covered

- `key_eval`, `learn_from_key` and `diar_eval` still load their models in the app
  worker (one at a time, as before). Moving them is the same pattern; not done here.
- Lines with no stored level are not judged faint while planning. The host still drops
  faint spans by measured level.
- If deleting a voice folder after a meeting's deletion fails, there is no queued
  fallback. The 24 h expiry and start-up purge still delete it.

## R730 run: peak memory per model

(filled in below after the run)

## "Best possible speaker identification" prompt

**Not started.** Nothing in the repo, plan, tracker or reports covers it:

- voiceprints built from confirmed meeting speech;
- the W2V-BERT, ReDimNet2 or VoxBlink2 models;
- score fusion;
- joint per-meeting assignment.

Related work that exists:

- 10.38 learns voiceprints from confirmed names.
- 10.46 / 10.59 compare sherpa-onnx WeSpeaker / 3D-Speaker models.
- 10.36 decides per speaker, not jointly.

This runner is what such a bake-off would use.

## Checklist (manual section 5)

Row 10.60 is In Progress until the R730 run is done; checked again at the end.
