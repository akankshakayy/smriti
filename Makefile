.PHONY: up down migrate dev backend worker create-admin test test-integration lint format health

BACKEND_CMD = uvicorn smriti_backend.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir backend/src
WORKER_CMD = python -m smriti_worker run

# Create .env from the example on first use.
.env:
	cp .env.example .env

up: .env
	docker compose up -d --wait

down:
	docker compose down

migrate: .env
	uv run alembic -c backend/alembic.ini upgrade head

# Everything in one terminal: Postgres, pending migrations, then backend + worker
# with labelled logs. Ctrl+C stops backend and worker; Postgres keeps running.
dev: up migrate
	uv run python scripts/devrun.py "backend=$(BACKEND_CMD)" "worker=$(WORKER_CMD)"

backend: .env
	uv run $(BACKEND_CMD)

worker: .env
	uv run $(WORKER_CMD)

# Create an admin user (prompts for username and password): make create-admin
create-admin: .env
	@printf "Admin username: " && read username && uv run python -m smriti_backend.cli create-admin --username "$$username"

test: .env
	uv run pytest

# Needs Postgres running (make up).
test-integration: .env
	uv run pytest --integration

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

health:
	curl -fsS http://127.0.0.1:8000/health
	@echo
