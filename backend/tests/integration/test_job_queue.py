from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue

pytestmark = pytest.mark.integration


def make_queue(sessions: sessionmaker[Session], backoff: float = 0) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=backoff)


def load(sessions: sessionmaker[Session], job_id: object) -> Job:
    with sessions() as session:
        job = session.get(Job, job_id)
        assert job is not None
        return job


def test_enqueue_then_claim(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("transcribe", {"meeting_id": 1})

    claimed = queue.claim_next()

    assert claimed is not None
    assert claimed.id == job_id
    assert claimed.stage == "transcribe"
    assert claimed.payload == {"meeting_id": 1}
    assert claimed.attempts == 1
    assert load(sessions, job_id).status == JobStatus.RUNNING


def test_enqueue_in_caller_transaction_waits_for_commit(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    with sessions() as session:
        job_id = queue.enqueue("transcribe", {}, session=session)
        assert queue.claim_next() is None  # not committed yet
        session.rollback()
    assert queue.claim_next() is None  # rolled back with the caller

    with sessions() as session:
        job_id = queue.enqueue("transcribe", {}, session=session)
        session.commit()
    claimed = queue.claim_next()
    assert claimed is not None and claimed.id == job_id


def test_claim_returns_none_when_empty(sessions: sessionmaker[Session]) -> None:
    assert make_queue(sessions).claim_next() is None


def test_claims_oldest_first_and_never_twice(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    first = queue.enqueue("a", {})
    second = queue.enqueue("b", {})

    claimed = [queue.claim_next(), queue.claim_next(), queue.claim_next()]

    assert [c.id if c else None for c in claimed] == [first, second, None]


def test_skips_jobs_locked_by_another_worker(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    queue.enqueue("a", {})

    with sessions.begin() as other_worker:
        other_worker.scalars(select(Job).with_for_update()).all()
        assert queue.claim_next() is None


def test_mark_succeeded(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("a", {})
    queue.claim_next()

    queue.mark_succeeded(job_id)

    job = load(sessions, job_id)
    assert job.status == JobStatus.SUCCEEDED
    assert job.finished_at is not None


def test_failure_schedules_retry_with_backoff(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions, backoff=60)
    job_id = queue.enqueue("a", {})
    queue.claim_next()

    status = queue.mark_failed(job_id, "boom")

    job = load(sessions, job_id)
    assert status == JobStatus.PENDING
    assert job.status == JobStatus.PENDING
    assert job.last_error == "boom"
    assert job.run_after > datetime.now(UTC)
    assert queue.claim_next() is None  # not due yet


def test_retry_is_claimable_again_and_counts_attempts(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions, backoff=0)
    job_id = queue.enqueue("a", {})
    queue.claim_next()
    queue.mark_failed(job_id, "boom")

    claimed = queue.claim_next()

    assert claimed is not None
    assert claimed.attempts == 2


def test_fails_permanently_after_max_attempts(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("a", {}, max_attempts=2)
    for _ in range(2):
        assert queue.claim_next() is not None
        status = queue.mark_failed(job_id, "boom")

    assert status == JobStatus.FAILED
    job = load(sessions, job_id)
    assert job.status == JobStatus.FAILED
    assert job.attempts == 2
    assert job.finished_at is not None


def test_non_retryable_failure_skips_retries(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("a", {})
    queue.claim_next()

    assert queue.mark_failed(job_id, "bad input", retryable=False) == JobStatus.FAILED


def test_requeue_running(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("a", {})
    queue.claim_next()

    assert queue.requeue_running() == 1
    assert load(sessions, job_id).status == JobStatus.PENDING
    assert queue.claim_next() is not None
