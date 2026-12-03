import threading
import time
import uuid
from collections.abc import Collection
from typing import Any

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from smriti_backend.jobs import ClaimedJob, JobStatus
from smriti_worker.runner import RunnerConfig, run_forever, run_once
from smriti_worker.stages import HANDLERS, Handler, PermanentError


class FakeQueue:
    """In-memory JobQueue that records what the runner reported."""

    def __init__(self, jobs: list[ClaimedJob] | None = None, *, holds_lease: bool = True) -> None:
        self.jobs = list(jobs or [])
        self.succeeded: list[uuid.UUID] = []
        self.failed: list[tuple[uuid.UUID, bool]] = []
        self.heartbeats = 0
        self.holds_lease = holds_lease

    def enqueue(
        self,
        stage: str,
        payload: dict[str, Any],
        *,
        max_attempts: int | None = None,
        session: Session | None = None,
    ) -> uuid.UUID:
        job_id = uuid.uuid4()
        self.jobs.append(ClaimedJob(job_id, stage, payload, 1, max_attempts or 3, uuid.uuid4()))
        return job_id

    def is_cancelled(self, job: ClaimedJob) -> bool:
        return False

    def mark_waiting(self, job: ClaimedJob, until: object) -> bool:
        self.waits = getattr(self, "waits", []) + [(job.id, until)]
        return self.holds_lease

    def mark_timed_out(self, job: ClaimedJob, limit_seconds: float) -> JobStatus | None:
        return self.mark_failed(job, "StageTimeLimitError", retryable=False)

    def claim_next(self, skip_stages: Collection[str] = (), **_: object) -> ClaimedJob | None:
        for i, job in enumerate(self.jobs):
            if job.stage not in skip_stages:
                return self.jobs.pop(i)
        return None

    def heartbeat(self, job: ClaimedJob) -> bool:
        self.heartbeats += 1
        return self.holds_lease

    def mark_succeeded(self, job: ClaimedJob) -> bool:
        if self.holds_lease:
            self.succeeded.append(job.id)
        return self.holds_lease

    def mark_failed(
        self, job: ClaimedJob, error: str, *, retryable: bool = True
    ) -> JobStatus | None:
        if not self.holds_lease:
            return None
        self.failed.append((job.id, retryable))
        return JobStatus.PENDING if retryable else JobStatus.FAILED


# Closures can't be sent to a spawned process: these tests run jobs in the worker.
INLINE = RunnerConfig(heartbeat_seconds=0.02, max_runtime_seconds=60, isolate=False)


def job(stage: str) -> ClaimedJob:
    return ClaimedJob(uuid.uuid4(), stage, {"meeting_id": 7}, 1, 3, uuid.uuid4())


def handlers_for(stage: str, handler: Handler) -> dict[str, Handler]:
    return {stage: handler}


def test_returns_false_when_no_jobs() -> None:
    assert run_once(FakeQueue(), HANDLERS, INLINE) is False


def test_success_is_recorded_and_payload_passed() -> None:
    seen: list[dict[str, Any]] = []
    j = job("record")
    queue = FakeQueue([j])

    assert run_once(queue, handlers_for("record", seen.append), INLINE) is True

    assert seen == [{"meeting_id": 7}]
    assert queue.succeeded == [j.id]
    assert queue.failed == []


def test_exception_is_retryable_failure() -> None:
    def boom(_payload: dict[str, Any]) -> None:
        raise RuntimeError("model crashed")

    j = job("boom")
    queue = FakeQueue([j])

    run_once(queue, handlers_for("boom", boom), INLINE)

    assert queue.failed == [(j.id, True)]
    assert queue.succeeded == []


def test_permanent_error_is_not_retried() -> None:
    def bad(_payload: dict[str, Any]) -> None:
        raise PermanentError("audio file is empty")

    j = job("bad")
    queue = FakeQueue([j])

    run_once(queue, handlers_for("bad", bad), INLINE)

    assert queue.failed == [(j.id, False)]


def test_unknown_stage_fails_without_retry() -> None:
    j = job("does-not-exist")
    queue = FakeQueue([j])

    run_once(queue, HANDLERS, INLINE)

    assert queue.failed == [(j.id, False)]


def test_ping_stage_is_registered() -> None:
    queue = FakeQueue([job("ping")])

    run_once(queue, HANDLERS, INLINE)

    assert len(queue.succeeded) == 1


def test_run_forever_drains_and_stops() -> None:
    stop = threading.Event()
    queue = FakeQueue([job("ping"), job("ping")])
    original_claim = queue.claim_next

    def claim_then_stop_when_empty(skip: Collection[str] = ()) -> ClaimedJob | None:
        claimed = original_claim()
        if claimed is None:
            stop.set()
        return claimed

    queue.claim_next = claim_then_stop_when_empty  # type: ignore[method-assign]

    run_forever(queue, HANDLERS, poll_interval=0.01, stop=stop, config=INLINE)

    assert len(queue.succeeded) == 2


def test_run_forever_survives_database_outage() -> None:
    stop = threading.Event()
    queue = FakeQueue()
    calls = 0

    def flaky_claim(skip: Collection[str] = ()) -> ClaimedJob | None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("SELECT", {}, Exception("connection refused"))
        stop.set()
        return None

    queue.claim_next = flaky_claim  # type: ignore[method-assign]

    run_forever(queue, HANDLERS, poll_interval=0.01, stop=stop, config=INLINE)

    assert calls == 2


def test_transcribe_stage_is_registered() -> None:
    assert "transcribe" in HANDLERS


def test_transcribe_rejects_payload_without_conversation_id() -> None:
    queue = FakeQueue([ClaimedJob(uuid.uuid4(), "transcribe", {"x": 1}, 1, 3, uuid.uuid4())])

    run_once(queue, HANDLERS, INLINE)

    assert queue.failed[0][1] is False  # permanent: retrying cannot help


def test_the_lease_is_renewed_while_the_stage_runs() -> None:
    queue = FakeQueue([job("slow")])

    run_once(queue, handlers_for("slow", lambda _p: time.sleep(0.2)), INLINE)

    assert queue.heartbeats >= 3
    assert len(queue.succeeded) == 1


def test_a_result_after_the_lease_was_taken_over_is_not_recorded() -> None:
    queue = FakeQueue([job("slow")], holds_lease=False)

    assert run_once(queue, handlers_for("slow", lambda _p: time.sleep(0.05)), INLINE) is True

    assert (queue.succeeded, queue.failed) == ([], [])


def test_paused_stages_are_left_waiting() -> None:
    queue = FakeQueue()
    queue.enqueue("summarize", {})
    seen: list[dict[str, Any]] = []
    assert (
        run_once(queue, handlers_for("summarize", seen.append), INLINE, None, {"summarize"})
        is False
    )
    assert seen == [] and len(queue.jobs) == 1  # still waiting, not failed
    assert run_once(queue, handlers_for("summarize", seen.append), INLINE) is True
    assert len(seen) == 1


def test_slots_run_light_jobs_together_and_heavy_ones_alone() -> None:
    """WORKER_SLOTS (10.25): a meeting's summary and action points run at the same
    time; a second heavy stage waits while one runs."""
    from smriti_worker.runner import SlotGate

    stop = threading.Event()
    queue = FakeQueue([job("transcribe"), job("diarize"), job("summarize"), job("extract_actions")])
    lock = threading.Lock()
    running: set[str] = set()
    together: list[frozenset[str]] = []
    done: list[str] = []

    def work(stage: str) -> Handler:
        def handler(payload: dict[str, Any]) -> None:
            with lock:
                running.add(stage)
                together.append(frozenset(running))
            time.sleep(0.15)
            with lock:
                running.discard(stage)
                done.append(stage)
                if len(done) == 4:
                    stop.set()

        return handler

    handlers = {s: work(s) for s in ("transcribe", "diarize", "summarize", "extract_actions")}
    run_forever(queue, handlers, poll_interval=0.01, stop=stop, config=INLINE, slots=3)

    assert sorted(done) == ["diarize", "extract_actions", "summarize", "transcribe"]
    heavy = {"transcribe", "diarize"}
    assert all(len(seen & heavy) <= 1 for seen in together)
    assert any({"summarize", "extract_actions"} <= seen for seen in together)

    gate = SlotGate()
    q = FakeQueue([job("transcribe"), job("diarize")])
    first = gate.claim(q, ())
    assert first is not None and gate.claim(q, ()) is None  # diarize waits
    gate.release(first)
    assert gate.claim(q, ()) is not None
