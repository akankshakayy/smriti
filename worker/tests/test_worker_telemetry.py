"""The worker records a pipeline_stage_finished event for every job, written in its
own transaction; telemetry never fails a job."""

import uuid
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import Conversation, MeetingType
from smriti_backend.jobs import ClaimedJob, Job, JobStatus, PostgresJobQueue
from smriti_backend.telemetry import Event, EventType
from smriti_backend.telemetry.direct import DirectTelemetry
from smriti_backend.telemetry.models import TelemetryEvent
from smriti_worker.runner import RunnerConfig, run_once
from smriti_worker.stages import PermanentError

INLINE = RunnerConfig(heartbeat_seconds=0.05, max_runtime_seconds=60, isolate=False)
CID = str(uuid.uuid4())


class Queue:
    def __init__(self, stage: str, *, holds_lease: bool = True, attempts: int = 1) -> None:
        self.job = ClaimedJob(
            uuid.uuid4(), stage, {"conversation_id": CID}, attempts, 3, uuid.uuid4()
        )
        self.holds_lease = holds_lease
        self.results: list[str] = []

    def is_cancelled(self, job: ClaimedJob) -> bool:
        return False

    def mark_waiting(self, job: ClaimedJob, until: object) -> bool:
        self.waits = getattr(self, "waits", []) + [(job.id, until)]
        return self.holds_lease

    def mark_timed_out(self, job: ClaimedJob, limit_seconds: float) -> JobStatus | None:
        return self.mark_failed(job, "StageTimeLimitError", retryable=False)

    def claim_next(self, skip_stages: Collection[str] = (), **_: object) -> ClaimedJob | None:
        job, self.job = self.job, None  # type: ignore[assignment]
        return job

    def heartbeat(self, job: ClaimedJob) -> bool:
        return self.holds_lease

    def mark_succeeded(self, job: ClaimedJob) -> bool:
        self.results.append("succeeded")
        return self.holds_lease

    def mark_failed(
        self, job: ClaimedJob, error: str, *, retryable: bool = True
    ) -> JobStatus | None:
        self.results.append("failed")
        if not self.holds_lease:
            return None
        return (
            JobStatus.PENDING if retryable and job.attempts < job.max_attempts else JobStatus.FAILED
        )


class Sink:
    def __init__(self, broken: bool = False) -> None:
        self.events: list[Event] = []
        self.broken = broken

    def emit(self, event: Event) -> bool:
        if self.broken:
            raise ConnectionError("telemetry database down")
        self.events.append(event)
        return True


def ok(_payload: dict[str, Any]) -> None:
    pass


def boom(_payload: dict[str, Any]) -> None:
    raise RuntimeError("model crashed")


def bad(_payload: dict[str, Any]) -> None:
    raise PermanentError("audio file is empty")


@pytest.mark.parametrize(
    ("handler", "queue", "outcome", "error"),
    [
        (ok, Queue("transcribe"), "succeeded", None),
        (boom, Queue("transcribe"), "retry", "RuntimeError"),
        (boom, Queue("transcribe", attempts=3), "failed", "RuntimeError"),
        (bad, Queue("transcribe"), "failed", "PermanentError"),
        (ok, Queue("transcribe", holds_lease=False), "lost", None),
    ],
    ids=["succeeded", "retry", "gave-up", "permanent", "lease-lost"],
)
def test_every_finished_job_is_one_event(
    handler: Callable[[dict[str, Any]], None], queue: Queue, outcome: str, error: str | None
) -> None:  # noqa: ANN401
    sink = Sink()
    job = queue.job

    run_once(queue, {"transcribe": handler}, INLINE, sink)  # type: ignore[arg-type]

    [event] = sink.events
    assert event.type == EventType.PIPELINE_STAGE_FINISHED
    assert (event.user_id, str(event.conversation_id), event.resource_id) == (
        None,
        CID,
        str(job.id),
    )
    props = event.properties
    assert (props["stage"], props["outcome"], props["attempt"], props["error"]) == (
        "transcribe",
        outcome,
        job.attempts,
        error,
    )
    assert props["duration_ms"] >= 0


def test_an_unknown_stage_is_a_failed_event() -> None:
    sink = Sink()
    run_once(Queue("nope"), {}, INLINE, sink)  # type: ignore[arg-type]
    assert sink.events[0].properties["outcome"] == "failed"


def test_telemetry_never_fails_a_job() -> None:
    queue = Queue("transcribe")

    assert run_once(queue, {"transcribe": ok}, INLINE, Sink(broken=True)) is True  # type: ignore[arg-type]

    assert queue.results == ["succeeded"]


@pytest.mark.integration
def test_the_worker_writes_events_in_their_own_transaction(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        owner = create_local_user(db, username="w1", password="x" * 12)
        c = Conversation(
            title="t",
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )
        db.add(c)
        db.flush()
        cid = c.id
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    job_id = queue.enqueue("diarize", {"conversation_id": str(cid)})
    second = queue.enqueue("diarize", {"conversation_id": str(cid)})

    run_once(queue, {"diarize": ok}, INLINE, DirectTelemetry(sessions))
    # The telemetry database is unreachable: the event is dropped, the job is not.
    unreachable = sessionmaker(create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none"))
    run_once(queue, {"diarize": ok}, INLINE, DirectTelemetry(unreachable))

    with sessions() as db:
        [event] = db.scalars(select(TelemetryEvent)).all()
        statuses = {j.id: j.status for j in db.scalars(select(Job))}
    assert (event.event_type, event.conversation_id, event.resource_id) == (
        EventType.PIPELINE_STAGE_FINISHED,
        cid,
        str(job_id),
    )
    assert event.properties["outcome"] == "succeeded"
    assert statuses == {job_id: JobStatus.SUCCEEDED, second: JobStatus.SUCCEEDED}
