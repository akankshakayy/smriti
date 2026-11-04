"""Asking for a meeting's search chunks to be rebuilt.

Call `request_reindex` in the same transaction as whatever changes what the
chunks would be: a new transcript version (diarization, so also a
re-transcription), a speaker renamed, and, when it exists, a transcript
correction. A job already waiting will read the latest state, so no second
one is queued; one already running may have read the old state, so then a new
one is."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.jobs import Job, JobQueue, JobStatus

INDEX_STAGE = "index"


def request_reindex(
    session: Session, queue: JobQueue, conversation_id: uuid.UUID
) -> uuid.UUID | None:
    """Queue the `index` stage for this meeting (in `session`'s transaction).
    Returns the job id, or None if one is already waiting."""
    waiting = session.scalars(
        select(Job.id).where(
            Job.stage == INDEX_STAGE,
            Job.conversation_id == conversation_id,
            Job.status == JobStatus.PENDING,
        )
    ).first()
    if waiting is not None:
        return None
    return queue.enqueue(INDEX_STAGE, {"conversation_id": str(conversation_id)}, session=session)
