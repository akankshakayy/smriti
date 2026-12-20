"""Job queue interface and its Postgres implementation.

The worker and API use JobQueue only, so the backing store can be swapped later
(e.g. for a dedicated broker) without touching callers.

Leases: claiming a job gives it a lease (a fresh token and an expiry, on the
database clock). The worker renews it with `heartbeat` while the stage runs. A
lease that runs out means the worker died or stopped renewing (a hang it gave
up on): the next `claim_next` takes the job back, counting the lost run as an
attempt, and fails it once `max_attempts` are used up. Only the current lease
holder can finish a job, so a worker that lost its lease cannot record a
result over the one that took over.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import func, or_, select, true, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus

MAX_ERROR_LENGTH = 4000
# last_error of a job waiting for an AI usage limit to reset (plan 10.19).
WAITING_PREFIX = "AIUsageLimitWait"


def clip_error(error: str, limit: int = MAX_ERROR_LENGTH) -> str:
    """At most `limit` characters, keeping the start and, above all, the end: a
    traceback's last line names the exception, which is what explains a failure."""
    if len(error) <= limit:
        return error
    marker = "\n[... traceback shortened ...]\n"
    head = limit // 4
    return error[:head] + marker + error[-(limit - head - len(marker)) :]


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
    # Identifies this claim; heartbeats and results must present it.
    lease_token: uuid.UUID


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

    def claim_next(
        self,
        skip_stages: Collection[str] = (),
        *,
        only_stages: Collection[str] | None = None,
        organization_id: uuid.UUID | None = None,
    ) -> ClaimedJob | None:
        """Take back jobs whose lease expired, then atomically move the oldest due
        pending job (not of `skip_stages`; only of `only_stages` and of
        `organization_id` when given) to running under a new lease and return it."""
        ...

    def is_cancelled(self, job: ClaimedJob) -> bool:
        """True once the job was cancelled (the runner then stops it)."""
        ...

    def mark_timed_out(self, job: ClaimedJob, limit_seconds: float) -> JobStatus | None:
        """Record that the stage hit its hard time limit (failed, no retry)."""
        ...

    def mark_waiting(self, job: ClaimedJob, until: datetime) -> bool:
        """Wait for an AI usage limit to reset; the attempt is given back."""
        ...

    def heartbeat(self, job: ClaimedJob) -> bool:
        """Renew the lease. False if this claim no longer holds the job."""
        ...

    def mark_succeeded(self, job: ClaimedJob) -> bool:
        """Record success. False (and nothing changed) if the lease was lost."""
        ...

    def mark_failed(
        self, job: ClaimedJob, error: str, *, retryable: bool = True
    ) -> JobStatus | None:
        """Record a failure. Returns PENDING if a retry was scheduled, FAILED if not,
        or None (nothing changed) if the lease was lost."""
        ...


class PostgresJobQueue:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        default_max_attempts: int,
        retry_backoff_seconds: float,
        lease_seconds: float = 120.0,
    ) -> None:
        self._sessions = sessions
        self._default_max_attempts = default_max_attempts
        self._retry_backoff_seconds = retry_backoff_seconds
        self._lease = timedelta(seconds=lease_seconds)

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

    def claim_next(
        self,
        skip_stages: Collection[str] = (),
        *,
        only_stages: Collection[str] | None = None,
        organization_id: uuid.UUID | None = None,
    ) -> ClaimedJob | None:
        """The next due job, not of `skip_stages`; with `only_stages`, only of those
        (and, with `organization_id`, only that organization's: a remote worker)."""
        with self._sessions.begin() as session:
            self._take_back_expired(session)
        stmt = (
            select(Job)
            .where(
                Job.status == JobStatus.PENDING,
                Job.run_after <= func.now(),
                Job.stage.not_in(skip_stages) if skip_stages else true(),
                Job.stage.in_(only_stages) if only_stages is not None else true(),
                Job.organization_id == organization_id if organization_id else true(),
            )
            # Run again jobs (10.62) wait behind every other due job, so a run someone
            # asked for never holds up a new meeting or a live transcription.
            .order_by(Job.payload.has_key("run_id"), Job.run_after, Job.created_at)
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
            if job.first_started_at is None:
                job.first_started_at = job.started_at
            job.finished_at = None
            token = job.lease_token = uuid.uuid4()
            job.lease_expires_at = func.now() + self._lease
            return ClaimedJob(
                job.id, job.stage, dict(job.payload), job.attempts, job.max_attempts, token
            )

    def _take_back_expired(self, session: Session) -> None:
        """Running jobs whose lease ran out: retry them, or fail them if they have no
        attempts left. Rows another worker is handling right now are skipped."""
        expired = session.scalars(
            select(Job)
            .where(
                Job.status == JobStatus.RUNNING,
                or_(Job.lease_expires_at.is_(None), Job.lease_expires_at < func.now()),
            )
            .with_for_update(skip_locked=True)
        ).all()
        for job in expired:
            job.last_error = (
                f"lease expired during attempt {job.attempts}: the worker stopped renewing it "
                "(it died, or the job hung and was given up on)"
            )
            job.lease_token = None
            job.lease_expires_at = None
            if job.attempts < job.max_attempts:
                job.transition(JobStatus.PENDING)
                job.run_after = func.now()
            else:
                job.transition(JobStatus.FAILED)
                job.finished_at = datetime.now(UTC)

    def heartbeat(self, job: ClaimedJob) -> bool:
        with self._sessions.begin() as session:
            result = session.execute(
                update(Job)
                .where(
                    Job.id == job.id,
                    Job.status == JobStatus.RUNNING,
                    Job.lease_token == job.lease_token,
                )
                .values(lease_expires_at=func.now() + self._lease)
            )
            return result.rowcount == 1

    def is_cancelled(self, job: ClaimedJob) -> bool:
        """True once someone cancelled the job (checked every few seconds while it runs)."""
        with self._sessions() as session:
            status = session.scalar(select(Job.status).where(Job.id == job.id))
            return status == JobStatus.CANCELLED

    def mark_succeeded(self, job: ClaimedJob) -> bool:
        with self._sessions.begin() as session:
            row = self._held(session, job)
            if row is None:
                return False
            row.transition(JobStatus.SUCCEEDED)
            row.finished_at = datetime.now(UTC)
            row.last_error = None
            row.lease_token = row.lease_expires_at = None
            return True

    def mark_failed(
        self, job: ClaimedJob, error: str, *, retryable: bool = True
    ) -> JobStatus | None:
        with self._sessions.begin() as session:
            row = self._held(session, job)
            if row is None:
                return None
            row.last_error = clip_error(error)
            row.lease_token = row.lease_expires_at = None
            if retryable and row.attempts < row.max_attempts:
                row.transition(JobStatus.PENDING)
                delay = self._retry_backoff_seconds * 2 ** (row.attempts - 1)
                row.run_after = datetime.now(UTC) + timedelta(seconds=delay)
            else:
                row.transition(JobStatus.FAILED)
                row.finished_at = datetime.now(UTC)
            return row.status

    def mark_waiting(self, job: ClaimedJob, until: datetime) -> bool:
        """An AI usage limit is reached until `until` (plan 10.19): the job waits until
        then and this attempt is given back (it did not fail). False if the lease was
        lost."""
        with self._sessions.begin() as session:
            row = self._held(session, job)
            if row is None:
                return False
            row.transition(JobStatus.PENDING)
            row.attempts = max(0, row.attempts - 1)
            row.run_after = until
            row.last_error = f"{WAITING_PREFIX}: until {until.isoformat()}"
            row.lease_token = row.lease_expires_at = None
            return True

    def mark_timed_out(self, job: ClaimedJob, limit_seconds: float) -> JobStatus | None:
        """The stage ran past its hard time limit: failed, not retried (it can be
        queued again by hand, e.g. with another provider)."""
        return self.mark_failed(
            job,
            f"StageTimeLimitError: stopped after its time limit of {limit_seconds:.0f} s",
            retryable=False,
        )

    @staticmethod
    def _held(session: Session, job: ClaimedJob) -> Job | None:
        """The job's row, locked, if this claim still holds its lease."""
        row = session.get(Job, job.id, with_for_update=True)
        if row is None:
            raise LookupError(f"job {job.id} not found")
        if row.status != JobStatus.RUNNING or row.lease_token != job.lease_token:
            return None
        return row
