"""Cancelling a meeting's pipeline (10.17): every pending or running job of the
meeting becomes `cancelled`. A running job's process is stopped by its worker within
JOB_CANCEL_CHECK_SECONDS (the Indic worker hears it at its next heartbeat). What was
done before is kept (finished stages, earlier transcript versions); a cancelled
stage can be queued again, also with another provider."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.jobs import Job, JobStatus


@dataclass(frozen=True)
class Cancelled:
    job_id: uuid.UUID
    stage: str
    was: str


def cancel_pipeline(
    db: Session, conversation_id: uuid.UUID, actor_id: uuid.UUID | None
) -> list[Cancelled]:
    """Cancel the meeting's pending and running jobs (in the caller's transaction)."""
    jobs = db.scalars(
        select(Job)
        .where(
            Job.conversation_id == conversation_id,
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
        .order_by(Job.created_at)
        .with_for_update()
    ).all()
    out = []
    now = datetime.now(UTC)
    for job in jobs:
        was = job.status.value
        job.transition(JobStatus.CANCELLED)
        job.finished_at = now
        job.cancelled_by = actor_id
        job.lease_token = job.lease_expires_at = None
        job.last_error = None
        out.append(Cancelled(job.id, job.stage, was))
    return out
