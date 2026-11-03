"""Job queue interface and its Postgres implementation.

The worker and API use JobQueue only, so the backing store can be swapped later
(e.g. for a dedicated broker) without touching callers.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus

MAX_ERROR_LENGTH = 4000


def conversation_of(payload: dict[str, Any]) -> uuid.UUID | None:
    """The conversation a job's payload names, if any."""
    value = payload.get("conversation_id")
    try:
        return uuid.UUID(str(value)) if value is not None else None
    except ValueError:
        return None  # the handler rejects it as a permanent error


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    stage: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int


class JobQueue(Protocol):
    def enqueue(
        self,
        stage: str,
        payload: dict[str, Any],
        *,
        max_attempts: int | None = None,
        session: Session | None = None,
    ) -> uuid.UUID:
        """Add a job. With `session`, the job is part of the caller's transaction and
        only becomes visible when the caller commits; otherwise it is committed now.
        """
        ...

    def claim_next(self) -> ClaimedJob | None:
        """Atomically move the oldest due pending job to running and return it."""
        ...

    def mark_succeeded(self, job_id: uuid.UUID) -> None: ...

    def mark_failed(self, job_id: uuid.UUID, error: str, *, retryable: bool = True) -> JobStatus:
        """Record a failure. Returns PENDING if a retry was scheduled, else FAILED."""
        ...

    def requeue_running(self) -> int:
        """Return jobs left running by a dead worker to pending. Returns how many."""
        ...


class PostgresJobQueue:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        default_max_attempts: int,
        retry_backoff_seconds: float,
    ) -> None:
        self._sessions = sessions
        self._default_max_attempts = default_max_attempts
        self._retry_backoff_seconds = retry_backoff_seconds

    def enqueue(
        self,
        stage: str,
        payload: dict[str, Any],
        *,
        max_attempts: int | None = None,
        session: Session | None = None,
    ) -> uuid.UUID:
        job = Job(
            id=uuid.uuid4(),
            stage=stage,
            payload=payload,
            conversation_id=conversation_of(payload),
            max_attempts=max_attempts or self._default_max_attempts,
        )
        if session is not None:
            session.add(job)
        else:
            with self._sessions.begin() as own_session:
                own_session.add(job)
        return job.id

    def claim_next(self) -> ClaimedJob | None:
        stmt = (
            select(Job)
            .where(Job.status == JobStatus.PENDING, Job.run_after <= func.now())
            .order_by(Job.run_after, Job.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        with self._sessions.begin() as session:
            job = session.scalars(stmt).first()
            if job is None:
                return None
            job.transition(JobStatus.RUNNING)
            job.attempts += 1
            job.started_at = datetime.now(UTC)
            return ClaimedJob(job.id, job.stage, dict(job.payload), job.attempts, job.max_attempts)

    def mark_succeeded(self, job_id: uuid.UUID) -> None:
        with self._sessions.begin() as session:
            job = self._get_for_update(session, job_id)
            job.transition(JobStatus.SUCCEEDED)
            job.finished_at = datetime.now(UTC)
            job.last_error = None

    def mark_failed(self, job_id: uuid.UUID, error: str, *, retryable: bool = True) -> JobStatus:
        with self._sessions.begin() as session:
            job = self._get_for_update(session, job_id)
            job.last_error = error[:MAX_ERROR_LENGTH]
            if retryable and job.attempts < job.max_attempts:
                job.transition(JobStatus.PENDING)
                delay = self._retry_backoff_seconds * 2 ** (job.attempts - 1)
                job.run_after = datetime.now(UTC) + timedelta(seconds=delay)
            else:
                job.transition(JobStatus.FAILED)
                job.finished_at = datetime.now(UTC)
            return job.status

    def requeue_running(self) -> int:
        # Bulk update bypasses Job.transition; running -> pending is an allowed transition.
        with self._sessions.begin() as session:
            result = session.execute(
                update(Job)
                .where(Job.status == JobStatus.RUNNING)
                .values(status=JobStatus.PENDING, run_after=func.now())
            )
            return result.rowcount

    @staticmethod
    def _get_for_update(session: Session, job_id: uuid.UUID) -> Job:
        job = session.get(Job, job_id, with_for_update=True)
        if job is None:
            raise LookupError(f"job {job_id} not found")
        return job
