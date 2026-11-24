# Deploying Smriti on the R730 with eko-deploy (17.1–17.3)

**Date:** 2026-11-24 · **Live:** https://indev.eko.in/smriti/ (release r0003) · **Branches:** `feat/eko-deploy`, `fix/eko-postgres-uid`, `docs/eko-deploy-report` (one merge each).

**Checks:** before each merge, lint, the Python suite, web tests and the web build passed (stop-on-failure script). The first two branches ran 679 Python tests.

**No secrets in this report:** no passwords, tokens or keys appear here, in the repository or in any log I printed. The one exception is at the end (Notes).

## 1. Checks before any change

| | Result |
|---|---|
| Server | Dell R730, Ubuntu 24.04.5, 40 cores, 125 GiB RAM, no GPU, one 1.8 TB disk (84% used, 282 GB free) |
| Your user | no Docker access, no passwordless sudo; member of `eko-deploy-users` |
| Ports 80/443 | the server's nginx, with a Let's Encrypt certificate for `indev.eko.in` (valid to Feb 2027) |
| `indev.eko.in` | resolves to the **public** IP; the internal LAN address is 192.168.1.10. Your laptop (office Wi-Fi 192.168.30.0/24) cannot reach that LAN address |
| Platform | `eko-deploy` (self-service: Docker builds, routes at `https://indev.eko.in/<project>/`, secrets, rollback, verification), max 4 GB / 4 CPUs per user |

**Decisions, in order:**
- I first proposed systemd user services, with a list of things IT would need to do.
- You chose **eko-deploy**, so nothing is needed from IT.
- Claude CLI for **all** LLM work, using a long-lived token from `claude setup-token`.
- Sarvam for transcription.
- **Keep the allow-list** (rule 1 unchanged).
- **Keyword-only search**: Claude has no embedding model, and the containers can't reach the server's Ollama.
- The **public URL** is acceptable (Smriti login required).

## 2. What was built (`feat/eko-deploy`)

- **One image** (`deploy/Dockerfile`). It holds the API, the web app (built for `/smriti/`), the worker, `pg_dump`/`pg_restore` 16 and the native Claude Code 2.1.331 with auto-update off. One process, `smriti_backend.ops.supervisor`, runs inside it:
  - waits for Postgres and runs migrations;
  - creates the first admin;
  - starts uvicorn (`smriti_backend.serve`: API under `/api`, the web build at `/`, single-page-app fallback) and the worker; if either one exits, the container restarts;
  - checks `/api/health` every 5 minutes and logs `HEALTH FAILED` / `HEALTH RECOVERED`;
  - runs the nightly backup.
- **Postgres** (`pgvector/pgvector:0.8.0-pg16`) runs as a sidecar container on the project's private network only, as uid 10001 with a read-only filesystem.
- **`eko-deploy.toml`**: memory and CPU limits of 2 GB / 2 CPUs for the app and 768 MB / 1 CPU for Postgres; volumes `pgdata`, `storage` and `backups`; tmpfs mounts; uploads up to 100 MB per request; `ENVIRONMENT=development`, `LLM_PROVIDER=claude_cli`, `ASR_PROVIDER=sarvam`, `EMBEDDING_PROVIDER=none`.
- **`EMBEDDING_PROVIDER=none`**: chunks are indexed without vectors, and search reports "keyword search only" as a setting, not an outage.
- **First admin** (`cli bootstrap-admin`). It is created from the write-only secret `ADMIN_BOOTSTRAP_PASSWORD`, which you typed at eko-deploy's hidden prompt. An existing account is never changed.
- **Backups (17.2)**, `ops/backup.py`:
  - every night at 02:00 IST: `pg_dump` plus a tar of Storage, kept 14 days;
  - **each dump is restored into a scratch database** and compared with the live one (table count, migration, row counts of the key tables), then dropped;
  - the result goes to `last.json`; failures log `BACKUP FAILED`.
- **Monitoring (17.3)**:
  - `GET /admin/status` (admins, audited; counts only): health checks, jobs waiting / running / done / failed in 24 h, the last backup and its restore test, free disk, providers, release;
  - a **Status** page in the sidebar for admins;
  - eko-deploy's own health checks and `eko-deploy status`.
- **`scripts/eko_deploy.py`**, run from the laptop over SSH with the login in `.env`: `upload` (`git archive` of HEAD, so only tracked files, never `.env`), `init`, `secrets`, `admin-password`, `deploy`, `status`, `logs`, `restart`, `run`.
  - `POSTGRES_PASSWORD` and `JWT_SECRET` are generated new for the server, not copied from your laptop.
  - Other secrets are piped from `.env` into `eko-deploy secret set --stdin` and never printed.
- **Docs:** `docs/deployment.md` (update, restart, allow a recording, restore, logs, monitoring), plus a CLAUDE.md section and `.env.example` entries.
- **Tests:**
  - `test_serve.py`: API vs files vs client routes;
  - `test_deployment_ops.py`: keyword-only indexing and search; the admin created once and never reset; a real `pg_dump` + restore test + pruning; a failed backup gets recorded; the status page is admin-only;
  - `AdminStatusPage.test.tsx`.

**Local test before the server.** I built the image on the laptop and ran it under eko-deploy's restrictions: read-only filesystem, non-root user, tmpfs, named volumes, and a pgvector sidecar reached as `postgres`, with throwaway values. On a fresh database these all worked: migrations, the admin bootstrap, the worker, health, the web app under `/smriti/`, client routes, login, `/admin/status`, `claude --version`, and a real backup with a passing restore test. A Claude call without credentials gave the clear `ClaudeNotLoggedInError`. The local run caught two problems before the server did:
1. Vite 8 needs a newer Node than 22.11, so the image now uses Node 24.20.
2. eko-deploy refuses uids below 1000, so the Postgres sidecar now runs as uid 10001. This was found by `eko-deploy validate`; the fix is `fix/eko-postgres-uid`.

## 3. On the server

- **Code:** uploaded to `~/conversational_intelligence/smriti`; project `smriti` registered.
- **Secrets set** (names only): `POSTGRES_PASSWORD`, `JWT_SECRET` (both generated), `SARVAM_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, `CLOUD_ALLOWED_RECORDINGS`, and `ADMIN_BOOTSTRAP_PASSWORD`, which you typed and later removed.
- **Token check:** before pushing the Claude token, I tested it on the laptop with a one-line synthetic prompt. I ran it with an empty home folder, so your laptop login wasn't involved and only the token counted. It answered.
- **r0001**, `DEPLOY_OK_VERIFIED` (657 s):
  - public `/api/health` ok;
  - TLS from Let's Encrypt;
  - all migrations (0001–0033) applied on a fresh database;
  - admin **`akanksha`** created;
  - worker started;
  - **first backup ran right away, and its restore test into a scratch database passed (2.2 s)**.
- **Uploads:** you uploaded three meetings, `f4828db5-…`, `ad623120-…` and `b1882c2f-…`. I added them to `CLOUD_ALLOWED_RECORDINGS` and restarted the app.
- **The restart didn't apply the new allow-list.** All three transcriptions were refused (`… not in CLOUD_ALLOWED_RECORDINGS …; nothing was sent`). eko-deploy injects secrets only when it **creates** a container, so `restart` kept the old placeholder list. Rule 1's guard worked as intended: no audio left the server. The docs and the helper now say that a changed secret needs a **deploy**.
- **r0002 didn't start**: `ADMIN_BOOTSTRAP_PASSWORD` was still declared in the manifest after you unset it. r0001 stayed live, so nothing public changed. The manifest no longer declares it; the docs explain how to add it back for a new install only.
- **r0003**, `DEPLOY_OK_VERIFIED` (42 s, from cache), live with the three-meeting allow-list.
  - Health ok.
  - App container 215 MB / 2 GB, Postgres 51 MB / 768 MB.
  - eko-deploy uses 2.8 GB of your 4 GB quota for this project; rm-voice-agent uses 1 GB.

**eko-deploy's verification findings (all releases):**
- Missing security headers and HSTS (low). I'll fix these in the app next.
- Containers can reach the host's SSH port (medium). That's a host firewall matter for the server admins; your rm-voice-agent gets the same finding.
- Image scan blocked, because the platform has no scanner configured.

## 4. Status of the checklist

| Item | Status |
|---|---|
| 17.1 Deploy (HTTPS, private Postgres, secrets in eko-deploy only, restart on failure and reboot, log rotation, fresh database, admin from an interactive password) | **Done**. Logs rotate at 10 MB × 3 per container (eko-deploy's setting), not 30 days |
| 17.2 Backups, plus a real restore test | **Done on the server** (first run passed). Same physical disk as the data, since there's only one |
| 17.3 Monitoring (health every 5 min, admin status page, failures logged) | **Done**. Email/Teams alerts later |
| 4. Verify the full pipeline from your browser | **Open**: the three transcriptions were refused before r0003. Press **Retry** on each meeting now; then I'll check every stage (transcription, speakers, screening, summary, action points, search, Q&A) |

## Notes

- **Password in my session output.** Your `.env` writes the server login as `Username = … / Password = …`. During the first read-only server check, my filter didn't hide that form, and the SSH password appeared in my tool output in that session (on your laptop, nowhere else). Since you want credentials never printed, consider changing it and moving to an SSH key.
- **One step out of order.** `docs/eko-deploy-report` was deployed (as r0003) before its merge gate, because the live release needed the manifest fix to apply the allow-list. It differs from `main` only in that manifest line and in docs. The gate ran before the merge.
- **Tests now ignore cloud settings in `.env`.** The merge gate for this report first failed (17 tests): your local `.env` now selects `claude_cli`, `sarvam` and `development`, and the tests read `.env`. Every test now starts on premises (an autouse fixture in `conftest.py`); tests about the cloud providers set them explicitly. Nothing was merged red.
- **Restores need a server admin.** eko-deploy gives users no shell inside containers. The commands are in `docs/deployment.md`.
- **The deployment is `ENVIRONMENT=development`** with cloud providers for allow-listed recordings only, as rule 1 requires. The sidebar shows the "dev only" badges.
