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
