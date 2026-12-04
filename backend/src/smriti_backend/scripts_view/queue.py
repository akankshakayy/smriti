"""Queueing the Roman view (plan 10.29), in the caller's transaction.

Call `request_romanize` wherever the current lines change (a new screened version,
a line correction). A waiting job reads the latest lines, so no second one is queued.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.jobs import Job, JobQueue, JobStatus

ROMANIZE_STAGE = "romanize"
TRANSLATE_STAGE = "translate_transcript"


def _waiting(session: Session, stage: str, conversation_id: uuid.UUID) -> bool:
    return (
        session.scalars(
            select(Job.id).where(
                Job.stage == stage,
                Job.conversation_id == conversation_id,
                Job.status == JobStatus.PENDING,
            )
        ).first()
        is not None
    )


def request_romanize(
    session: Session, queue: JobQueue, conversation_id: uuid.UUID
) -> uuid.UUID | None:
    if _waiting(session, ROMANIZE_STAGE, conversation_id):
        return None
    return queue.enqueue(ROMANIZE_STAGE, {"conversation_id": str(conversation_id)}, session=session)


def request_translation(
    session: Session, queue: JobQueue, conversation_id: uuid.UUID
) -> uuid.UUID | None:
    if _waiting(session, TRANSLATE_STAGE, conversation_id):
        return None
    return queue.enqueue(
        TRANSLATE_STAGE, {"conversation_id": str(conversation_id)}, session=session
    )


def backfill_romanize(session: Session, queue: JobQueue) -> int:
    """Queue the Roman view for every meeting with a transcript and none yet (older
    meetings, run once at start-up); returns how many were queued."""
    from smriti_backend.conversations.models import Transcript
    from smriti_backend.conversations.versions import current_transcript_ids
    from smriti_backend.scripts_view.models import Script, SegmentScript

    done = select(SegmentScript.conversation_id).where(SegmentScript.script == Script.ROMAN.value)
    waiting = select(Job.conversation_id).where(
        Job.stage == ROMANIZE_STAGE, Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING])
    )
    ids = session.scalars(
        select(Transcript.conversation_id)
        .where(Transcript.id.in_(current_transcript_ids()))
        .where(Transcript.conversation_id.not_in(done))
        .where(Transcript.conversation_id.not_in(waiting.where(Job.conversation_id.is_not(None))))
        .distinct()
    ).all()
    for cid in ids:
        queue.enqueue(ROMANIZE_STAGE, {"conversation_id": str(cid)}, session=session)
    return len(ids)
