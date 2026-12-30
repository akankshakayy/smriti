# Deploying Smriti (eko-deploy on the R730)

Smriti runs on the EKO R730 (`indev.eko.in`) through **eko-deploy**, the server's
self-service platform: it builds the image, runs the containers behind nginx at

**https://indev.eko.in/smriti/** (Let's Encrypt TLS; Smriti login required)

and keeps releases, secrets, logs and rollback. Everything below runs from your
laptop with `scripts/eko_deploy.py`, which logs in to the server with the details in
your `.env` (`hostname`, `port`, `Username`, `Password`, or `LLM_SERVER_*`) and
never prints them.

## What runs

| Container | What | Limits |
|---|---|---|
| `web` (image from `deploy/Dockerfile`) | `python -m smriti_backend.ops.supervisor`: migrations, first admin, API + web app (`smriti_backend.serve`, port 8080; API under `/api`), the worker, the nightly backup, `/health` checks | 2 GB, 2 CPUs |
| `postgres` (`pgvector/pgvector:0.8.0-pg16`) | the database, only on the project's private network (never published) | 768 MB, 1 CPU |

Volumes (kept across releases and rollbacks): `pgdata` (database), `storage`
(`/data`: recordings, transcripts' raw output, temporary files), `backups`
(`/backups`). eko-deploy restarts a container that stops (`unless-stopped`), also
after a reboot, and rotates container logs (10 MB × 3 per container).

**Configuration** (`eko-deploy.toml`): `ENVIRONMENT=development`, Claude Code for
every LLM call (`LLM_PROVIDER=claude_cli`), Sarvam for speech-to-text
(`ASR_PROVIDER=sarvam`), **keyword-only search** (`EMBEDDING_PROVIDER=none`: the
containers cannot reach the server's Ollama), diarization on the container's CPU.

**Rule 1 (CLAUDE.md):** Claude and Sarvam are cloud services. They only process
recordings whose ids are in the `CLOUD_ALLOWED_RECORDINGS` secret. A new recording
is refused at transcription (job failed, audited) until its id is added; then
restart and retry the stage (see below). The sidebar shows "Claude (cloud) – dev
only" and "Sarvam (cloud) – dev only".

## Secrets (write-only, eko-deploy's store; never in a file of the repo)

| Secret | Where it comes from |
|---|---|
| `POSTGRES_PASSWORD`, `JWT_SECRET`, `VOICEPRINT_KEY` | generated once by `eko_deploy.py secrets` (never copied from the laptop). `VOICEPRINT_KEY` encrypts voiceprints (plan 10.12): losing it makes them unreadable (people re-enroll); backups hold only the encrypted voiceprints |
| `SARVAM_API_KEY` | your `.env` → `eko_deploy.py secrets` |
| `CLAUDE_CODE_OAUTH_TOKEN` | run `claude setup-token` on your laptop, put the token in `.env` → `eko_deploy.py secrets` |
| `CLOUD_ALLOWED_RECORDINGS` | comma-separated conversation ids in your `.env` → `eko_deploy.py secrets` |
| `ADMIN_BOOTSTRAP_PASSWORD` | you type it: `eko_deploy.py admin-password` (hidden prompt) |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | the Google OAuth client IT created (plan 3.10): your `.env` → `eko_deploy.py secrets` |
| `INITIAL_ADMIN_EMAILS` | comma-separated e-mails made admin at their first Google sign-in: your `.env` → `eko_deploy.py secrets` |
| `ADMIN_BOOTSTRAP_EMAIL` | the first admin's e-mail, so their Google sign-in links to that account: your `.env` → `eko_deploy.py secrets` |
| `BREAK_GLASS_ADMIN_EMAIL` | (once password sign-in is turned off) the emergency admin's e-mail: your `.env` → `eko_deploy.py secrets`, then add it to `secrets` in `eko-deploy.toml` |

The first admin (`ADMIN_BOOTSTRAP_USERNAME=akanksha`) is created on the first start
if no such user exists; an existing account is never changed. Once you have logged
in, remove the password: `python scripts/eko_deploy.py run secret unset smriti ADMIN_BOOTSTRAP_PASSWORD`,
and keep `ADMIN_BOOTSTRAP_PASSWORD` out of `secrets` in `eko-deploy.toml` (a declared
secret that is not set stops every deploy). For a brand-new install, add it to the
list for the first deploy only.

`ADMIN_BOOTSTRAP_EMAIL` gives that admin an e-mail at start-up, once, audited, so a
Google sign-in with it links to the existing account instead of creating a new one.
It never overwrites an e-mail and changes nothing when another account already has
this one: the log then says `admin bootstrap e-mail: DUPLICATE: account '…'` with
what that account holds (meetings, action points, voiceprint, preferences), never the
address. Check with `python scripts/eko_deploy.py logs | grep "admin bootstrap"`.

## Google sign-in (plan 3.10)

Staff sign in with their Eko Google account. The server checks, from Google's
validated ID token, that the account belongs to the `eko.co.in` Workspace (`hd`) and
that the e-mail is verified; everything else is refused with a clear message and
audited. **IT** creates a Google Cloud OAuth client of type *Web application* in Eko's
Workspace and registers exactly this **authorized redirect URI**:

    https://indev.eko.in/smriti/api/auth/google/callback

(`PUBLIC_BASE_URL` + `/api/auth/google/callback`; no JavaScript origin is needed: the
browser never talks to Google's API directly). Set the client as *Internal* so only
Workspace accounts see it, and keep 2-step verification enforced in the Workspace
admin console: Smriti relies on Google for the second factor. Client id and secret
go into `.env` and `eko_deploy.py secrets`, then **deploy** (not restart).

The first Google sign-in creates a member (name and e-mail from Google), or links the
existing account with the same e-mail; `INITIAL_ADMIN_EMAILS` become admins. A
sign-in lasts `SESSION_MAX_HOURS` (8). Password sign-in stays on
(`PASSWORD_LOGIN_ENABLED = "true"` in `eko-deploy.toml`) until Google sign-in is
confirmed; to turn it off, give the emergency admin account an e-mail, put it in
`BREAK_GLASS_ADMIN_EMAIL` (`.env` → `eko_deploy.py secrets`, and declare it in
`secrets`), remove `PASSWORD_LOGIN_ENABLED` from `env` and deploy. Only that account
can then use a password; every use is on the *Status* page.

## First deployment

```
python scripts/eko_deploy.py upload           # committed main -> ~/conversational_intelligence/smriti
python scripts/eko_deploy.py init             # register project "smriti" (once)
python scripts/eko_deploy.py secrets          # generated + from .env
python scripts/eko_deploy.py admin-password   # type the admin password
python scripts/eko_deploy.py deploy           # page checks, build (≈10 min the first time), verify, publish
python scripts/eko_deploy.py status
```

## The Indic worker on the host (plan 10.17)

Speech-to-text runs first on **Indic-Transcribe core** (float32, the pinned revision),
on the R730 host under the project user (no sudo), as the user service
`smriti-indic-worker` (like Ollama). It asks the app for work over HTTPS with its
service token, so the containers need no route to the host. While it is down (not
seen for `INDIC_WORKER_ALIVE_SECONDS`), meetings go to Whisper in the app
(`fallback_reason` `worker_down`, admins notified).

```
python scripts/indic_worker_host.py token       # INDIC_WORKER_TOKEN in .env (once; never printed)
python scripts/eko_deploy.py secrets            # ... and into eko-deploy (the app keeps its hash)
python scripts/indic_worker_host.py upload      # committed main
python scripts/indic_worker_host.py setup       # its own env, same versions as the 4.13 runs
python scripts/indic_worker_host.py configure   # the host's .env (through stdin)
python scripts/indic_worker_host.py install     # enable + start the service
python scripts/indic_worker_host.py status | logs | restart | stop
```

It reuses the models already on the host (the 4.13 cache and the diarization ONNX
files) and uses at most 16 threads. Revoke its token from the admin API
(`POST /api/admin/service-tokens/{id}/revoke`): the worker gets 401 at once; a new
token needs `token` (after removing the old line from `.env`), `secrets`, `deploy`,
`configure`, `restart`.

## The voice-model runner on the host (plan 10.60)

The voice evals (`voice_diag`, the `voice_eval` model bake-off) load several
speaker-embedding models; they never run in the 2 GB app container. The app only plans
(times only) and scores (numpy); the user service `smriti-voice-host` on the R730 claims
the work with its own service token (scope `voice`), fetches the tracks it needs while
holding the lease, runs **each model in its own process** (its peak memory is reported
per model) under the service's `MemoryMax`, and posts the embeddings back. The app keeps
them sealed with `VOICE_EMBED_KEY` only until its `voice_score` stage reads them, and
deletes them then, on failure or cancel, at worker start-up, with a meeting, and 24 hours
after the job was queued whatever happens (CLAUDE.md, *Voice host*).

```
python scripts/voice_host_host.py token       # VOICE_HOST_TOKEN + VOICE_EMBED_KEY in .env (once)
python scripts/eko_deploy.py secrets          # both into eko-deploy (the app keeps the token's hash)
python scripts/indic_worker_host.py upload    # the committed code (shared checkout)
python scripts/voice_host_host.py configure   # the host's .env.voice (through stdin)
python scripts/voice_host_host.py install     # enable + start the service
python scripts/voice_host_host.py status | logs | progress | restart | stop
```

Then queue a run with a one-time start-up action: `OPS_VOICE_DIAG_MEETINGS="<title>"`
or `OPS_VOICE_EVAL=true`. `progress` shows the host's numbers (per model: load time,
size, peak memory, real-time factor); the results are `VOICE DIAG …` / `VOICE EVAL …`
log lines and an `eval_runs` row.

## One-time start-up actions

`OPS_RETRANSCRIBE` (a secret, from `.env`) asks the next start to re-transcribe one
meeting, e.g. `{"title": "...", "owner": "...", "providers": ["indic_worker"]}`:
`OPS_DELAY_SECONDS` (300) after start, when the previous release is gone, the one
meeting with exactly that title and owner has its running stages cancelled and a new
transcription queued. Nothing happens unless exactly one meeting matches; it runs
once (audited) and may stay set. The log shows only `ops retranscribe: <n> matching
meeting(s)` and the meeting's id.

**Meeting e-mail** (18.6): the mail server is in `eko-deploy.toml`; the sending account is the
secret `SMTP_USERNAME` (an eko.co.in Workspace account) and its Google app password is the secret `SMTP_PASSWORD`, typed by its owner in a terminal
with `python scripts/eko_deploy.py mail-password` (hidden). `MEETING_EMAIL_CONTACT` is the
footer's contact. `OPS_SEND_MEETING_EMAIL=<meeting id>` sends one approved meeting at start-up instead of at 9 pm
(once; only from its owner's own address; `MEETING EMAIL NOW` in the log). `OPS_TEST_EMAIL` sends one test e-mail (no meeting content) to that address
(any domain) once per sending account; the log line is `TEST EMAIL`. All four are declared, so a deploy stops while one is unset.

`OPS_RUN_STAGES` (also a secret) queues failed or cancelled stages of one meeting again,
e.g. `{"conversation_id": "<id>", "stages": ["summarize"]}` (the later stages follow);
once per request, audited; the log shows `ops run stages: <n> of <m> stage(s) queued`.

Voice checks (10.40-10.42, `ops/voice_check.py`, plain env in `eko-deploy.toml`), each
once (audited), numbers only in the log: every start logs `VOICE ENROLLMENT REPORT`;
`OPS_VOICE_RERECORD_NOTICE=true` sends the re-record notice (`VOICE RERECORD NOTICE`);
`OPS_RERUN_VOICE_MATCHING_SINCE=<YYYY-MM-DD>` logs `VOICE MATCHING REPORT` (phase
before), re-runs matching (`VOICE MATCHING RERUN`) and logs the report again (phase
after) once the jobs are done; `OPS_REIDENTIFY_MEETING=<title>` logs `MEETING SPEAKERS`
before, Re-identify with the saved count if not run since (`MEETING REIDENTIFY`), and
after; `OPS_ANSWER_KEY_MEETINGS=<title>[,<title>…]` logs `ANSWER KEY` per meeting (10.43:
speakers labelled enrolled / not enrolled / unknown / unlabelled, numbers only). Read them
with `python scripts/eko_deploy.py logs --tail 100000 | grep -E "VOICE|MEETING|ANSWER"`
(the log keeps the newest lines only: read it within the hour after a deploy).

## Update to a new version

Merge to `main` as usual, then:

```
make deploy        # = python scripts/eko_deploy.py upload && python scripts/eko_deploy.py deploy
```

**Real recordings before every change to transcription or speaker separation** (10.79):
`python scripts/release_check.py start` runs the committed code on real speech on the R730,
beside the live worker at low priority; `python scripts/release_check.py status` shows the
numbers. `deploy` and the Indic worker's `upload` refuse code that has not passed
(`~/conversational_intelligence/release-check/passed.json`, numbers and a hash only).

What it runs on are **short excerpts** (10.80), at most 5 minutes each, named in
`OPS_TEST_EXCERPTS` as `<meeting id>@<start ms>-<end ms>` (`!` behind a window that once
stopped the separation library). Smriti cuts them itself, seals them with
`TEST_EXCERPT_KEY` (created on the server) in the meeting's own folder, and deletes them
with the meeting, at the end of its organization's retention, or when they leave the list
(checked every minute). Only the check's own service token (scope `release_check`) can
fetch them; the check holds them in memory (tmpfs) while it runs. Never copy a recording
into a folder for testing. Once per install: `python scripts/release_check.py token`,
then `eko_deploy.py secrets`.

**The recorder when a device sleeps** (12.10): `make qa-recorder-check` stops the test
browser's processes for 25 s while it records, then ends its microphone, as an Android and
as an Edge profile of Chromium. Real phones are tried by hand (checklist in
`reports/2026-12-30-recorder-awake.md`).

**Page checks before every deploy** (14.21, `qa/README.md`): `deploy` first makes sure
this checkout is clean and is exactly the uploaded commit, then runs `make qa-app-check`
on it (every page as member and admin on made-up data: broken links, titles, noindex,
the 404 page, footer year, logo link, image sizes, sideways scrolling at 360/390/768/1280
px, crash pages in the light/dark screenshots, and the 2.5 s first-load budget on a
throttled phone). Any problem stops the deploy before eko-deploy is called; the report
is `qa/out/app/report.md`. A passing run for the same commit is reused. It needs
`make up` and `make db-scratch-setup` (once) on this laptop.

eko-deploy builds the new release next to the running one (blue/green), waits until
`/api/health` answers, then switches the route. Migrations run on start. The
Postgres sidecar is not recreated (its data volume stays); after changing its
settings in `eko-deploy.toml`, run `python scripts/eko_deploy.py run recreate-service smriti postgres` first.

**Roll back:** `python scripts/eko_deploy.py run rollback smriti` (data volumes are
untouched; a release whose migrations changed the database cannot always run on the
newer schema: check the migration before rolling back across one).

## Allow a recording for Claude and Sarvam

1. Upload it in the app; copy its id from the address bar (`/conversations/<id>`).
2. Add it to `CLOUD_ALLOWED_RECORDINGS` in your `.env` (comma-separated).
3. `python scripts/eko_deploy.py secrets && python scripts/eko_deploy.py deploy`
   (**deploy, not restart**: eko-deploy injects secrets only when it creates a
   container; `restart` keeps the old values. The build comes from cache, a few minutes.)
4. On the meeting page, retry the failed stage (or `POST /conversations/{id}/stages/transcribe/retry`).

Best done **before** pressing *Start processing*: then nothing has to be retried.

## Claude for every Eko meeting (plan 10.35, temporary)

The product owner decided on 04-Dec that, until the on-prem LLM worker exists, Claude
writes the summaries and action points of **every** meeting of the operator
organization (Eko), without listing each one. Speech-to-text stays on the R730.

- On for Eko through `CLOUD_LLM_ALL_MEETINGS = "true"` in `eko-deploy.toml` (the
  install default for the operator organization; still needs `ENVIRONMENT=development`).
  The supervisor audits the change once and logs `CLOUD LLM ALL MEETINGS on for 1
  organization(s)` at every start.
- An operator admin can turn it off (or on) on **Admin › Organization** ("Cloud AI for
  every meeting"); the organization's own value then wins over the install default, and
  every change is audited with from/to.
- The web recorder's notice then says the summary and action points are written by a
  cloud AI service while the audio and transcript stay on Eko's servers (notice version
  `web-recorder-2-cloud-summaries` is stored with each meeting).
- To end it: set `CLOUD_LLM_ALL_MEETINGS = "false"` (or switch it off on the
  Organization page) and deploy; the listed ids and `CLOUD_ALLOWED_FROM` keep working.

## Transcription fallback and the Sarvam credit meter (plan 4.11)

`ASR_PROVIDERS="sarvam,faster_whisper"`: Sarvam first; **Whisper on the app's own CPU**
takes over when

- Sarvam has **no credits** (402 `insufficient_quota_error`, or 429
  `seat_budget_exhausted_error`): at once;
- Sarvam keeps **rate-limiting** (429) after `SARVAM_RATE_LIMIT_RETRIES` (5) retries with
  backoff (1, 2, 4, 8, 16 s);
- Sarvam is **down** (5xx, network, a job stuck past `SARVAM_JOB_TIMEOUT_SECONDS`) for longer
  than `SARVAM_FALLBACK_AFTER_SECONDS` (600 s);
- the meeting is **not in `CLOUD_ALLOWED_RECORDINGS`** (Whisper is on premises, so any
  meeting may use it; no alert for this case).

A **rejected key** (403 `invalid_api_key_error`) does not fall back: the job fails and every
admin gets an Inbox notification "Sarvam rejected its API key". A real fallback also
notifies admins, and the meeting page shows "Transcribed with fallback (Whisper)" with the
reason.

**Credit meter:** the app counts the audio seconds it sends to Sarvam (Sarvam has no
balance API) per day and month; the Status page shows today, this month and
`SARVAM_MONTHLY_BUDGET_HOURS`; admins are notified once a month at 80% and at 100%. Top
up credits on Sarvam's dashboard (Settings → Billing); the meter does not stop Sarvam.

**Re-transcribe with Sarvam** (after topping up): on the meeting page (owner) or on the
Status page (admins: one meeting or *Re-transcribe all with Sarvam*). It adds a new raw
version (nothing is overwritten) and the later steps rerun on it. Only for meetings in
`CLOUD_ALLOWED_RECORDINGS`.

## Restart

A restart keeps the container's environment: **after changing a secret, deploy**
(`python scripts/eko_deploy.py deploy`) instead.

```
python scripts/eko_deploy.py restart                         # the app (API + worker)
python scripts/eko_deploy.py run restart --service postgres smriti
```

## Logs

```
python scripts/eko_deploy.py logs                        # app: API, worker, backups, health
python scripts/eko_deploy.py logs --service postgres
python scripts/eko_deploy.py run logs --release r0003 --build smriti   # a build log
```

What to look for: `HEALTH FAILED` / `HEALTH RECOVERED` (the supervisor's own
`/api/health` check every 5 minutes), `BACKUP FAILED` / `backup ok`, `job ... failed`
(a pipeline stage), `CloudNotAllowedError` (a recording not on the allow-list),
`ClaudeNotLoggedInError` (the Claude token expired or is missing),
`SarvamConfigError` (key or audio problem). eko-deploy keeps the last 30 MB per
container; the app logs no meeting text.

## Monitoring

- **Status page** (admins): sidebar → *Status*, or `GET /api/admin/status`: health
  checks, jobs waiting / running / failed in 24 h, the last backup and its restore
  test, free disk, providers, release.
- `eko-deploy status smriti` (`python scripts/eko_deploy.py status`): containers,
  health, CPU and memory.
- eko-deploy's own verification (`python scripts/eko_deploy.py run verify smriti`).

Alerts by email or Teams come later.

## Backups and restore

Nightly at 02:00 IST the app writes into the `backups` volume:
`db/smriti-<time>.dump` (pg_dump custom format) and
`storage/storage-<time>.tar.gz`, keeps 14 days, and **restores every dump into a
scratch database** (`smriti_restore_test`), compares tables, migration and row
counts with the live database, and drops it. The result is `last.json`, shown on
the status page; failures log `BACKUP FAILED`.

The backups are on the same physical disk as the data (the server has one disk):
they protect against mistakes and corruption, not against losing the disk. Ask IT
for a second disk or a NAS path to copy them to.

**Restore** (into the live database; stop using the app first). eko-deploy has no
shell into containers, so restoring is an administrator task on the server:

```
# on the server, as an eko-deploy admin (or ask one):
docker exec eko-smriti-web ls /backups/db                         # pick a dump
docker exec eko-smriti-web sh -c 'PGPASSWORD=$POSTGRES_PASSWORD pg_restore --clean --if-exists --no-owner \
  -h postgres -U smriti -d smriti /backups/db/smriti-<time>.dump'
docker exec eko-smriti-web sh -c 'cd /data && tar -xzf /backups/storage/storage-<time>.tar.gz --strip-components=1'
python scripts/eko_deploy.py restart
```

(The container names follow `eko-<project>-<service>`; check them with
`python scripts/eko_deploy.py status`.)

## Release later, when a meeting is finished (the laptop may be closed)

```bash
python scripts/eko_deploy.py upload
python scripts/release_when_idle.py start <conversation id>   # runs the gates here, then waits on the server
python scripts/release_when_idle.py status                    # or: cancel
```

The user service `smriti-release-when-idle` on the server reads the app's log once a minute
and releases once: the meeting's summary is checked, no job runs, nobody has recorded for 10
minutes. It gives up after 10 hours.

## Local check of the image (before deploying)

```
docker build -f deploy/Dockerfile -t smriti-local:test .
```

The report `reports/2026-11-24-eko-deploy.md` shows how it was smoke-tested under
the same restrictions (read-only filesystem, non-root user, tmpfs, volumes, a
pgvector sidecar).
