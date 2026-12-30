"""Jobs in their own processes, against Postgres: a job that runs past its stage's
hard time limit is stopped and fails (no retry), a cancelled job is stopped within
seconds and stays cancelled, a job process that crashes is retried, and a worker that dies leaves a
lease that runs out, after which the next run takes the job over: one success,
no duplicates."""

import multiprocessing
import os
import signal
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue
from smriti_worker import testing
from smriti_worker.runner import RunnerConfig, run_once

pytestmark = pytest.mark.integration

LEASE = 2.0
FAST = RunnerConfig(heartbeat_seconds=0.2, max_runtime_seconds=1.5, isolate=True)


def make_queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(
        sessions, default_max_attempts=3, retry_backoff_seconds=0, lease_seconds=LEASE
    )


def load(sessions: sessionmaker[Session], job_id: object) -> Job:
    with sessions() as session:
        job = session.get(Job, job_id)
        assert job is not None
        return job


def wait_for(condition: object, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():  # type: ignore[operator]
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(0.05)


def alive(pid: int) -> bool:
    status = Path(f"/proc/{pid}/status")
    try:
        return "State:\tZ" not in status.read_text()
    except FileNotFoundError:
        return False


def test_a_job_past_its_time_limit_is_stopped_and_fails_without_a_retry(
    sessions: sessionmaker[Session],
) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("hang", {}, max_attempts=2)

    started = time.monotonic()
    assert run_once(queue, {"hang": testing.hang}, FAST)
    assert time.monotonic() - started < 15  # stopped, not waited out

    job = load(sessions, job_id)
    assert (job.status, job.attempts) == (JobStatus.FAILED, 1)
    assert "StageTimeLimitError" in (job.last_error or "")
    assert multiprocessing.active_children() == []  # the hung process is gone


def test_each_stage_can_have_its_own_time_limit(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("hang", {})
    config = RunnerConfig(
        heartbeat_seconds=0.2,
        max_runtime_seconds=600,
        isolate=True,
        stage_max_seconds=(("hang", 1.0),),
    )
    started = time.monotonic()
    run_once(queue, {"hang": testing.hang}, config)
    assert time.monotonic() - started < 15
    job = load(sessions, job_id)
    assert job.status == JobStatus.FAILED
    assert "time limit of 1 s" in (job.last_error or "")


def test_a_cancelled_job_is_stopped_within_seconds_and_stays_cancelled(
    sessions: sessionmaker[Session],
) -> None:
    import threading

    queue = make_queue(sessions)
    job_id = queue.enqueue("hang", {})
    config = RunnerConfig(
        heartbeat_seconds=0.5, max_runtime_seconds=600, isolate=True, cancel_check_seconds=0.5
    )
    done = threading.Event()
    threading.Thread(
        target=lambda: (run_once(queue, {"hang": testing.hang}, config), done.set()), daemon=True
    ).start()
    wait_for(lambda: load(sessions, job_id).status == JobStatus.RUNNING)
    with sessions.begin() as session:
        job = session.get(Job, job_id)
        assert job is not None
        job.transition(JobStatus.CANCELLED)
    cancelled_at = time.monotonic()
    assert done.wait(15)
    assert time.monotonic() - cancelled_at < 8  # within a few seconds
    job = load(sessions, job_id)
    assert job.status == JobStatus.CANCELLED  # not overwritten as failed or retried
    assert multiprocessing.active_children() == []


def test_a_crashed_job_process_is_a_retryable_failure(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("crash", {})

    run_once(queue, {"crash": testing.crash}, FAST)

    job = load(sessions, job_id)
    assert job.status == JobStatus.PENDING
    assert "exited with code 3" in (job.last_error or "")


def test_isolated_job_succeeds_and_reports_errors(
    sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    queue = make_queue(sessions)
    ok = queue.enqueue("record_run", {"log": str(tmp_path / "ok.log")})
    bad = queue.enqueue("record_run", {})  # no "log": KeyError in the job process

    run_once(queue, {"record_run": testing.record_run}, FAST)
    run_once(queue, {"record_run": testing.record_run}, FAST)

    assert load(sessions, ok).status == JobStatus.SUCCEEDED
    failed = load(sessions, bad)
    assert failed.status == JobStatus.PENDING
    assert "KeyError: 'log'" in (failed.last_error or "")


def test_a_dead_worker_s_job_is_taken_over_after_its_lease_expires(
    sessions: sessionmaker[Session], test_engine: Engine, tmp_path: Path
) -> None:
    queue = make_queue(sessions)
    log = tmp_path / "runs.log"
    job_id = queue.enqueue("record_run", {"log": str(log), "seconds": 600})
    url = test_engine.url.render_as_string(hide_password=False)
    worker = multiprocessing.get_context("spawn").Process(
        target=testing.run_one_job, args=(url, LEASE, 0.2)
    )
    worker.start()
    wait_for(lambda: log.exists() and log.read_text().strip())
    job_process = int(log.read_text().split()[0])
    assert load(sessions, job_id).status == JobStatus.RUNNING

    os.kill(worker.pid, signal.SIGKILL)  # type: ignore[arg-type]
    worker.join()

    # Its job process notices and exits; the lease is still held for now.
    wait_for(lambda: not alive(job_process), timeout=10)
    assert run_once(queue, {"record_run": testing.record_run}, FAST) is False
    # Once the lease runs out, the next run takes the job over and finishes it.
    time.sleep(LEASE + 0.5)
    assert run_once(queue, {"record_run": testing.record_run}, FAST) is True

    job = load(sessions, job_id)
    assert (job.status, job.attempts) == (JobStatus.SUCCEEDED, 2)
    assert "lease expired during attempt 1" not in (job.last_error or "")  # cleared on success
    assert len(log.read_text().split()) == 2  # the killed run and the one that finished


def test_an_ai_usage_limit_waits_until_the_reset_without_using_an_attempt(
    sessions: sessionmaker[Session],
) -> None:
    from datetime import UTC, datetime, timedelta

    queue = make_queue(sessions)
    until = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)
    job_id = queue.enqueue("limited", {"until": until.isoformat()}, max_attempts=1)
    assert run_once(queue, {"limited": testing.usage_limited}, FAST)
    job = load(sessions, job_id)
    assert (job.status, job.attempts) == (JobStatus.PENDING, 0)  # the attempt given back
    assert job.run_after == until
    assert (job.last_error or "").startswith("AIUsageLimitWait")
    assert run_once(queue, {"limited": testing.usage_limited}, FAST) is False  # not due yet


def test_a_test_job_is_stopped_for_a_meeting_and_starts_again_later(
    sessions: sessionmaker[Session],
) -> None:
    """10.78: `key_eval` hangs here; a meeting's diarization arrives."""
    queue = make_queue(sessions)
    job_id = queue.enqueue("key_eval", {})
    config = RunnerConfig(heartbeat_seconds=0.5, cancel_check_seconds=0.5)
    done = threading.Event()
    threading.Thread(
        target=lambda: (run_once(queue, {"key_eval": testing.hang}, config), done.set()),
        daemon=True,
    ).start()
    wait_for(lambda: load(sessions, job_id).status == JobStatus.RUNNING)
    queue.enqueue("diarize", {})
    assert done.wait(20)
    job = load(sessions, job_id)
    assert (job.status, job.attempts, job.last_error) == (JobStatus.PENDING, 0, None)
    real = queue.claim_next()
    assert real is not None and real.stage == "diarize"
    assert multiprocessing.active_children() == []
