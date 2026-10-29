import threading
import uuid
from typing import Any

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from smriti_backend.jobs import ClaimedJob, JobStatus
from smriti_worker.runner import run_forever, run_once
from smriti_worker.stages import HANDLERS, Handler, PermanentError


class FakeQueue:
    """In-memory JobQueue that records what the runner reported."""

    def __init__(self, jobs: list[ClaimedJob] | None = None) -> None:
        self.jobs = list(jobs or [])
        self.succeeded: list[uuid.UUID] = []
        self.failed: list[tuple[uuid.UUID, bool]] = []
        self.requeued = False

    def enqueue(
        self,
        stage: str,
        payload: dict[str, Any],
        *,
        max_attempts: int | None = None,
        session: Session | None = None,
    ) -> uuid.UUID:
        job_id = uuid.uuid4()
        self.jobs.append(ClaimedJob(job_id, stage, payload, 1, max_attempts or 3))
        return job_id

    def claim_next(self) -> ClaimedJob | None:
        return self.jobs.pop(0) if self.jobs else None

    def mark_succeeded(self, job_id: uuid.UUID) -> None:
        self.succeeded.append(job_id)

    def mark_failed(self, job_id: uuid.UUID, error: str, *, retryable: bool = True) -> JobStatus:
        self.failed.append((job_id, retryable))
        return JobStatus.PENDING if retryable else JobStatus.FAILED

    def requeue_running(self) -> int:
        self.requeued = True
        return 0


def job(stage: str) -> ClaimedJob:
    return ClaimedJob(uuid.uuid4(), stage, {"meeting_id": 7}, 1, 3)


def handlers_for(stage: str, handler: Handler) -> dict[str, Handler]:
    return {stage: handler}


def test_returns_false_when_no_jobs() -> None:
    assert run_once(FakeQueue(), HANDLERS) is False


def test_success_is_recorded_and_payload_passed() -> None:
    seen: list[dict[str, Any]] = []
    j = job("record")
    queue = FakeQueue([j])

    assert run_once(queue, handlers_for("record", seen.append)) is True

    assert seen == [{"meeting_id": 7}]
    assert queue.succeeded == [j.id]
    assert queue.failed == []


def test_exception_is_retryable_failure() -> None:
    def boom(_payload: dict[str, Any]) -> None:
        raise RuntimeError("model crashed")

    j = job("boom")
    queue = FakeQueue([j])

    run_once(queue, handlers_for("boom", boom))

    assert queue.failed == [(j.id, True)]
    assert queue.succeeded == []


def test_permanent_error_is_not_retried() -> None:
    def bad(_payload: dict[str, Any]) -> None:
        raise PermanentError("audio file is empty")

    j = job("bad")
    queue = FakeQueue([j])

    run_once(queue, handlers_for("bad", bad))

    assert queue.failed == [(j.id, False)]


def test_unknown_stage_fails_without_retry() -> None:
    j = job("does-not-exist")
    queue = FakeQueue([j])

    run_once(queue, HANDLERS)

    assert queue.failed == [(j.id, False)]


def test_ping_stage_is_registered() -> None:
    queue = FakeQueue([job("ping")])

    run_once(queue, HANDLERS)

    assert len(queue.succeeded) == 1


def test_run_forever_requeues_then_drains_and_stops() -> None:
    stop = threading.Event()
    queue = FakeQueue([job("ping"), job("ping")])
    original_claim = queue.claim_next

    def claim_then_stop_when_empty() -> ClaimedJob | None:
        claimed = original_claim()
        if claimed is None:
            stop.set()
        return claimed

    queue.claim_next = claim_then_stop_when_empty  # type: ignore[method-assign]

    run_forever(queue, HANDLERS, poll_interval=0.01, stop=stop)

    assert queue.requeued
    assert len(queue.succeeded) == 2


def test_run_forever_survives_database_outage() -> None:
    stop = threading.Event()
    queue = FakeQueue()
    calls = 0

    def flaky_claim() -> ClaimedJob | None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("SELECT", {}, Exception("connection refused"))
        stop.set()
        return None

    queue.claim_next = flaky_claim  # type: ignore[method-assign]

    run_forever(queue, HANDLERS, poll_interval=0.01, stop=stop)

    assert calls == 2


def test_transcribe_stage_is_registered() -> None:
    assert "transcribe" in HANDLERS


def test_transcribe_rejects_payload_without_conversation_id() -> None:
    queue = FakeQueue([ClaimedJob(uuid.uuid4(), "transcribe", {"x": 1}, 1, 3)])

    run_once(queue, HANDLERS)

    assert queue.failed[0][1] is False  # permanent: retrying cannot help
