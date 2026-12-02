"""Stage handlers and a one-job worker for tests of the runner: job processes
that hang, crash or record themselves. They live in the package (not in tests/)
because job processes are spawned and import their handler by name. Never
registered in HANDLERS."""

import os
import time
from pathlib import Path
from typing import Any


def hang(payload: dict[str, Any]) -> None:
    time.sleep(3600)


def usage_limited(payload: dict[str, Any]) -> None:
    """Fails like an AI provider at its usage limit, resetting at payload["until"]
    (any exception with `resets_at` counts, as Claude's does)."""
    from datetime import datetime

    error = RuntimeError("usage limit")
    error.resets_at = datetime.fromisoformat(payload["until"])  # type: ignore[attr-defined]
    raise error


def crash(payload: dict[str, Any]) -> None:
    os._exit(3)


def record_run(payload: dict[str, Any]) -> None:
    """Append this process's pid to payload["log"]. The first run then sleeps
    payload["seconds"] (long enough to be killed); later runs return at once."""
    log = Path(payload["log"])
    first = not log.exists()
    with log.open("a") as f:
        f.write(f"{os.getpid()}\n")
    if first:
        time.sleep(float(payload.get("seconds", 0)))


def run_one_job(database_url: str, lease_seconds: float, heartbeat_seconds: float) -> None:
    """A worker process that runs one `record_run` job (and gets killed by the test)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from smriti_backend.jobs import PostgresJobQueue
    from smriti_worker.runner import RunnerConfig, run_once

    queue = PostgresJobQueue(
        sessionmaker(create_engine(database_url)),
        default_max_attempts=3,
        retry_backoff_seconds=0,
        lease_seconds=lease_seconds,
    )
    config = RunnerConfig(heartbeat_seconds=heartbeat_seconds, max_runtime_seconds=600)
    run_once(queue, {"record_run": record_run}, config)
