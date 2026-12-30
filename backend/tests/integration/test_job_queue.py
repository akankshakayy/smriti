import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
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
    claimed = queue.claim_next()
    assert claimed is not None

    assert queue.mark_succeeded(claimed) is True

    job = load(sessions, job_id)
    assert job.status == JobStatus.SUCCEEDED
    assert job.finished_at is not None
    assert (job.lease_token, job.lease_expires_at) == (None, None)


def test_failure_schedules_retry_with_backoff(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions, backoff=60)
    job_id = queue.enqueue("a", {})
    claimed = queue.claim_next()
    assert claimed is not None

    status = queue.mark_failed(claimed, "boom")

    job = load(sessions, job_id)
    assert status == JobStatus.PENDING
    assert job.status == JobStatus.PENDING
    assert job.last_error == "boom"
    assert job.run_after > datetime.now(UTC)
    assert queue.claim_next() is None  # not due yet


def test_retry_is_claimable_again_and_counts_attempts(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions, backoff=0)
    queue.enqueue("a", {})
    first = queue.claim_next()
    assert first is not None
    queue.mark_failed(first, "boom")

    claimed = queue.claim_next()

    assert claimed is not None
    assert claimed.attempts == 2
    assert claimed.lease_token != first.lease_token


def test_the_first_claim_is_kept_across_retries(sessions: sessionmaker[Session]) -> None:
    """Queue wait (plan 16.7) is measured to the first claim, not the latest attempt."""
    queue = make_queue(sessions, backoff=0)
    job_id = queue.enqueue("a", {})
    first = queue.claim_next()
    assert first is not None
    first_started = load(sessions, job_id).first_started_at
    assert first_started is not None
    queue.mark_failed(first, "boom")
    second = queue.claim_next()
    assert second is not None
    job = load(sessions, job_id)
    assert job.first_started_at == first_started
    assert job.started_at is not None and job.started_at >= first_started


def test_fails_permanently_after_max_attempts(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("a", {}, max_attempts=2)
    for _ in range(2):
        claimed = queue.claim_next()
        assert claimed is not None
        status = queue.mark_failed(claimed, "boom")

    assert status == JobStatus.FAILED
    job = load(sessions, job_id)
    assert job.status == JobStatus.FAILED
    assert job.attempts == 2
    assert job.finished_at is not None


def test_non_retryable_failure_skips_retries(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    queue.enqueue("a", {})
    claimed = queue.claim_next()
    assert claimed is not None

    assert queue.mark_failed(claimed, "bad input", retryable=False) == JobStatus.FAILED


def expire_lease(sessions: sessionmaker[Session], job_id: uuid.UUID) -> None:
    """As if the lease had run out: no heartbeat came in time."""
    with sessions.begin() as session:
        session.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(lease_expires_at=func.now() - timedelta(seconds=1))
        )


def test_a_claim_holds_a_lease_that_heartbeats_extend(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("a", {})
    claimed = queue.claim_next()
    assert claimed is not None
    first_expiry = load(sessions, job_id).lease_expires_at
    assert first_expiry is not None

    assert queue.heartbeat(claimed) is True

    job = load(sessions, job_id)
    assert job.lease_token == claimed.lease_token
    assert job.lease_expires_at is not None and job.lease_expires_at >= first_expiry


def test_an_expired_lease_is_claimed_again_and_counts_as_an_attempt(
    sessions: sessionmaker[Session],
) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("a", {"x": 1})
    dead_worker = queue.claim_next()
    assert dead_worker is not None
    assert queue.claim_next() is None  # still leased: nobody else may take it

    expire_lease(sessions, job_id)
    taken_over = queue.claim_next()

    assert taken_over is not None and taken_over.id == job_id
    assert (taken_over.attempts, taken_over.payload) == (2, {"x": 1})
    assert taken_over.lease_token != dead_worker.lease_token
    assert "lease expired during attempt 1" in (load(sessions, job_id).last_error or "")
    # The old claim can no longer renew or finish the job: no duplicate results.
    assert queue.heartbeat(dead_worker) is False
    assert queue.mark_succeeded(dead_worker) is False
    assert queue.mark_failed(dead_worker, "late") is None
    assert load(sessions, job_id).status == JobStatus.RUNNING
    assert queue.mark_succeeded(taken_over) is True
    assert load(sessions, job_id).status == JobStatus.SUCCEEDED


def test_an_expired_lease_with_no_attempts_left_fails_the_job(
    sessions: sessionmaker[Session],
) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("a", {}, max_attempts=2)
    for _ in range(2):
        assert queue.claim_next() is not None
        expire_lease(sessions, job_id)

    assert queue.claim_next() is None

    job = load(sessions, job_id)
    assert job.status == JobStatus.FAILED
    assert job.attempts == 2
    assert job.finished_at is not None
    assert "lease expired during attempt 2" in (job.last_error or "")


def test_two_workers_never_take_over_the_same_job(sessions: sessionmaker[Session]) -> None:
    queue_a, queue_b = make_queue(sessions), make_queue(sessions)
    job_id = queue_a.enqueue("a", {})
    assert queue_a.claim_next() is not None
    expire_lease(sessions, job_id)
    claims: list[object] = []
    barrier = threading.Barrier(4)

    def claim(queue: PostgresJobQueue) -> None:
        barrier.wait()
        claims.append(queue.claim_next())

    threads = [threading.Thread(target=claim, args=(q,)) for q in (queue_a, queue_b) * 2]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len([c for c in claims if c is not None]) == 1
    assert load(sessions, job_id).attempts == 2


# --- 10.78: a failed meeting tells its owner; tests give way to meetings -----------------


def meeting(sessions: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    from smriti_backend.auth.models import Role
    from smriti_backend.auth.service import create_local_user
    from smriti_backend.conversations.models import Conversation, MeetingType

    with sessions.begin() as db:
        owner = create_local_user(db, username="owner78", password="x" * 12)
        admin = create_local_user(db, username="admin78", password="x" * 12, role=Role.ADMIN)
        c = Conversation(title="T", owner_id=owner.id, meeting_type=MeetingType.IN_ROOM)
        db.add(c)
        db.flush()
        return c.id, owner.id, admin.id


def notices(sessions: sessionmaker[Session]) -> list:
    from smriti_backend.notifications.models import Notification

    with sessions() as db:
        return list(db.scalars(select(Notification).where(Notification.kind == "meeting_failed")))


def test_a_meeting_whose_worker_died_every_time_tells_owner_and_admin_once(
    sessions: sessionmaker[Session],
) -> None:
    cid, owner, admin = meeting(sessions)
    queue = make_queue(sessions)
    job_id = queue.enqueue("transcribe_indic", {"conversation_id": str(cid)}, max_attempts=2)
    for _ in range(2):
        assert queue.claim_next(only_stages=["transcribe_indic"]) is not None
        assert notices(sessions) == []  # not while it is still tried again
        with sessions.begin() as db:
            db.execute(update(Job).values(lease_expires_at=func.now() - timedelta(seconds=1)))
    assert queue.claim_next() is None
    assert load(sessions, job_id).status == JobStatus.FAILED
    got = notices(sessions)
    assert {n.user_id for n in got} == {owner, admin} and len(got) == 2
    assert got[0].conversation_id == cid
    assert (got[0].payload["stage"], got[0].payload["reason"]) == ("transcribe", "worker_stopped")
    assert "lease" not in str(got[0].payload)  # a code, never the raw error


def test_a_failure_that_is_retried_or_not_a_meetings_own_step_tells_nobody(
    sessions: sessionmaker[Session],
) -> None:
    cid, *_ = meeting(sessions)
    queue = make_queue(sessions, backoff=3600)
    queue.enqueue("summarize", {"conversation_id": str(cid)})
    job = queue.claim_next()
    assert job is not None and queue.mark_failed(job, "LLMError: no") == JobStatus.PENDING
    queue.enqueue("romanize", {"conversation_id": str(cid)})
    job = queue.claim_next()
    assert job is not None and queue.mark_failed(job, "x", retryable=False) == JobStatus.FAILED
    assert notices(sessions) == []


def test_the_failure_is_recorded_even_if_nobody_can_be_told(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from smriti_backend.pipeline import failures

    def broken(*_: object) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(failures, "notify_failed", broken)
    cid, *_ = meeting(sessions)
    queue = make_queue(sessions)
    job_id = queue.enqueue("diarize", {"conversation_id": str(cid)})
    job = queue.claim_next()
    assert job is not None
    queue.mark_failed(job, "x", retryable=False)
    assert load(sessions, job_id).status == JobStatus.FAILED


def test_tests_start_only_when_no_meeting_is_worked_on(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    queue.enqueue("separation_set", {})
    queue.enqueue("diarize_candidate", {})
    queue.enqueue("transcribe_indic", {})
    real = queue.claim_next(only_stages=["transcribe_indic"])
    assert real is not None
    assert queue.claim_next() is None  # while it runs, on this worker or another machine
    assert queue.claim_next(only_stages=["diarize_candidate"]) is None
    queue.mark_succeeded(real)
    assert queue.claim_next(only_stages=["diarize_candidate"]) is not None
    test = queue.claim_next()
    assert test is not None and test.stage == "separation_set"


def test_a_running_test_gives_way_and_keeps_its_attempts(sessions: sessionmaker[Session]) -> None:
    queue = make_queue(sessions)
    job_id = queue.enqueue("key_eval", {})
    test = queue.claim_next()
    assert test is not None and not queue.should_yield(test)
    queue.enqueue("transcribe_indic", {})  # another machine's work: no reason to stop
    assert not queue.should_yield(test)
    queue.enqueue("diarize", {})
    assert queue.should_yield(test)
    assert queue.mark_yielded(test)
    job = load(sessions, job_id)
    assert (job.status, job.attempts) == (JobStatus.PENDING, 0)
    real = queue.claim_next({"transcribe_indic"})
    assert real is not None and real.stage == "diarize" and not queue.should_yield(real)
