.PHONY: up down migrate db-backup db-scratch-setup dev eval-sync eval-sync-push eval-sync-pull llm-tokenizer eval eval-sarvam eval-draft golden-pack golden-fetch golden-correct compare-page llm-tunnel llm-tunnel-status llm-tunnel-down backend worker web web-install web-test web-build diarization-models create-admin test test-integration lint format health tracker tracker-check notices notices-check qa-photos qa-photo-check qa-app-check qa-recorder-check deploy bakeoff-fetch bakeoff-report bakeoff-review

BACKEND_CMD = uvicorn smriti_backend.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir backend/src
WORKER_CMD = python -m smriti_worker run
WEB_CMD = npm --prefix web run dev

# Create .env from the example on first use.
.env:
	cp .env.example .env

up: .env
	docker compose up -d --wait

down:
	docker compose down

# Every migration first dumps the dev database when a migration is pending (plan 3.11).
migrate: .env
	uv run python -m smriti_backend.ops.dev_backup --if-pending
	uv run alembic -c backend/alembic.ini upgrade head

# Dump the dev database into backups/dev-db/ (git-ignored), keeping the newest 7.
db-backup: .env
	uv run python -m smriti_backend.ops.dev_backup

# Once per machine: the scratch role for test and bake-off databases (no rights on dev).
db-scratch-setup: .env
	uv run python -m smriti_backend.ops.scratch_db

# Everything in one terminal: Postgres, pending migrations, then backend + worker + web
# with labelled logs. Ctrl+C stops them; Postgres keeps running.
dev: up migrate web/node_modules
	@python3 scripts/llm_tunnel.py check
	uv run python scripts/devrun.py "backend=$(BACKEND_CMD)" "worker=$(WORKER_CMD)" "web=$(WEB_CMD)"

# SSH tunnel: this machine's 127.0.0.1:11434 -> Ollama on the LLM server (LLM_SERVER_* in .env).
llm-tunnel: .env
	@python3 scripts/llm_tunnel.py up

llm-tunnel-status: .env
	@python3 scripts/llm_tunnel.py status

llm-tunnel-down: .env
	@python3 scripts/llm_tunnel.py down

backend: .env
	uv run $(BACKEND_CMD)

worker: .env
	uv run $(WORKER_CMD)

# Review web app (http://127.0.0.1:5173); proxies /api to the backend (web/.env).
web: web/node_modules
	$(WEB_CMD)

web/node_modules: web/package-lock.json
	npm --prefix web ci
	@touch web/node_modules

web-install:
	npm --prefix web ci

web-test: web/node_modules
	npm --prefix web run typecheck
	npm --prefix web test

web-build: web/node_modules
	npm --prefix web run build

# Speaker diarization models for the worker (~32 MB, checksummed) into data/models/diarization.
diarization-models:
	uv run python scripts/download_diarization_models.py

# The LLM's tokenizer (Qwen2.5, ~7 MB, checksummed) into data/models/tokenizers, so the
# context engine counts tokens exactly (without it, it uses a conservative estimate).
llm-tokenizer:
	uv run python scripts/download_llm_tokenizer.py

# Create an admin user (prompts for username and password): make create-admin
create-admin: .env
	@printf "Admin username: " && read username && uv run python -m smriti_backend.cli create-admin --username "$$username"

test: .env
	uv run pytest

# Needs Postgres running (make up).
test-integration: .env
	uv run pytest --integration

# Golden sets: transcription (WER, CER, missed speech, DER, RTF) and search (recall@5,
# recall@10, MRR). Results go to eval/results/<suite>/<time>-<commit>.json.
# Compare providers (development): make eval EVAL_ARGS="--llm-provider claude_cli"
#   make eval EVAL_ARGS="--asr-provider faster_whisper --asr-provider sarvam"
eval: .env
	uv run python -m smriti_eval all $(EVAL_ARGS)

# Every system scored against Sarvam's drafts of the golden calls ("agreement with
# Sarvam, not accuracy"), and the passages where Indic-Transcribe and Sarvam disagree
# most, listed on the correction page (plan 10.27).
eval-sarvam: .env
	uv run python -m smriti_eval sarvam-reference $(EVAL_ARGS)

# Draft a golden sample from a stored recording, to correct by hand:
#   make eval-draft CONVERSATION=<id> SAMPLE=<name>
eval-draft: .env
	uv run python -m smriti_eval asr-draft "$(CONVERSATION)" "$(SAMPLE)"

# Draft golden packs (transcript, summary, action points, 6 questions) for the meetings
# listed in eval/golden/selected.txt, one folder each in eval/golden/pack/ (README inside).
golden-pack: .env
	uv run python -m smriti_eval golden-pack

# Golden data (meeting audio, transcripts, questions) lives on Eko's server, never in git:
# copy newer files both ways with ~/conversational_intelligence/eval-data (nothing is deleted).
# Golden clips (plan 4.2.2): copy meetings from the Smriti server (asks for your login),
# then type references on the correction page (http://127.0.0.1:8765/).
GOLDEN_MEETINGS ?= f4828db5-5230-4946-9630-1829ffc8e82d ad623120-a65a-4822-b403-be8752ed65e5 b1882c2f-4299-4e85-9c87-a13d6722de18
golden-fetch: .env
	uv run python -m smriti_eval golden-fetch $(GOLDEN_MEETINGS) --longest-in-room

golden-correct: .env
	uv run python -m smriti_eval correct

# Every golden call with its audio and every draft side by side (127.0.0.1:8766; local
# only, coverage not accuracy). Data stays in the git-ignored eval/golden.
# Summary model bake-off (0.2.4, eval/bakeoff/README.md): copy one meeting you own.
bakeoff-fetch: .env
	uv run python -m smriti_eval bakeoff-fetch $(MEETING) $(if $(SESSION),--session,)

# Bake-off numbers (numbers only) and the blind review page (local, git-ignored).
bakeoff-report: .env
	uv run python -m smriti_eval bakeoff-report $(MEETING)

# Serve the blind review page on 127.0.0.1:8767 only: make bakeoff-review MEETING=<id>
bakeoff-review:
	@test -n "$(MEETING)" || { echo "MEETING=<conversation id> needed"; exit 1; }
	@echo "open http://127.0.0.1:8767/review.html"
	python3 -m http.server 8767 --bind 127.0.0.1 --directory eval/bakeoff/$(MEETING)

compare-page: .env
	uv run python -m smriti_eval compare

eval-sync: .env
	python3 scripts/eval_sync.py

eval-sync-push: .env
	python3 scripts/eval_sync.py push

eval-sync-pull: .env
	python3 scripts/eval_sync.py pull

# Task tracker (docs/Task_Tracker.xlsx, project "Meeting Summary"), rules in
# docs/Task_Tracker_User_Manual.docx. `tracker` rebuilds the rows from the plan sheet
# (docs/Smriti_Project_Plan.xlsx) and docs/task_tracker_text.toml, keeping Reviewer and
# Review Result; `tracker-check` must pass before any commit that touches the tracker.
app-guide: ## Regenerate docs/app-guide.md from the assistant's guide (plan 11.7)
	cd backend && uv run python -c "from smriti_backend.assistant.guide import render_markdown; open('../docs/app-guide.md', 'w').write(render_markdown())"

tracker:
	uv run python scripts/task_tracker.py generate
	uv run python scripts/task_tracker.py check --quiet

tracker-check:
	uv run python scripts/task_tracker.py check

# THIRD_PARTY_NOTICES.md: every dependency and model with its licence, flagging what
# restricts offering Smriti as a service (licenses/models.toml holds the curated part).
# `notices-check` fails when the committed file is out of date.
notices:
	uv run python scripts/third_party_notices.py

notices-check:
	uv run python scripts/third_party_notices.py --check

# Profile photo QA (14.16, qa/README.md): synthetic test photos, then the real-browser check.
QA_PHOTOS ?= qa/out/photos
QA_BASE_URL ?= http://127.0.0.1:8000
qa-photos:
	uv run --no-project --with pillow --with pillow-heif python -I qa/photos.py $(QA_PHOTOS)

qa-photo-check:
	uv run --no-project --with playwright python -I qa/photo_check.py --base-url $(QA_BASE_URL) --photos $(QA_PHOTOS) --out qa/out/check

# App check (14.18/14.21, qa/README.md): made-up data on a scratch database, the real API
# and web build, crawled in Chromium as member and admin, screenshots in light and dark.
qa-app-check: web-build
	uv run python qa/app_check/run.py $(QA_APP_ARGS)

# The recorder when a device sleeps or loses its microphone (12.10), in Chromium.
qa-recorder-check: web-build
	uv run python qa/app_check/run.py --recorder

# Deploy (14.21, docs/deployment.md): upload the committed HEAD, then deploy; the deploy
# runs the page checks on that commit first and stops if any fails.
deploy:
	uv run python scripts/eko_deploy.py upload
	uv run python scripts/eko_deploy.py deploy

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

health:
	curl -fsS http://127.0.0.1:8000/health
	@echo
