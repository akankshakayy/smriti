"""Queue the check of updated voiceprints (plan 10.71) after an answer key taught them."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.answer_key.models import AnswerKeyScore
from smriti_backend.answer_key.runs import CHECK
from smriti_backend.jobs import Job, JobQueue, JobStatus


def queue_check(
    db: Session,
    queue: JobQueue,
    conversation_id: uuid.UUID,
    key_number: int | None,
    requested_by: str | None,
) -> bool:
    """Once per key version that updated a voiceprint (None: the newest that did)."""
    stmt = (
        select(AnswerKeyScore)
        .where(
            AnswerKeyScore.conversation_id == conversation_id,
            AnswerKeyScore.kind == "learning",
            AnswerKeyScore.result["applied"].as_integer() > 0,
        )
        .order_by(AnswerKeyScore.created_at.desc())
    )
    if key_number is not None:
        stmt = stmt.where(AnswerKeyScore.key_number == key_number)
    learned = db.scalars(stmt.limit(1)).first()
    if learned is None:
        return False
    number = learned.key_number
    checked = db.scalar(
        select(AnswerKeyScore.id)
        .where(
            AnswerKeyScore.conversation_id == conversation_id,
            AnswerKeyScore.kind == "voiceprints",
            AnswerKeyScore.key_number == number,
        )
        .limit(1)
    )
    waiting = db.scalar(
        select(Job.id)
        .where(
            Job.stage == CHECK,
            Job.conversation_id == conversation_id,
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
        .limit(1)
    )
    if checked is not None or waiting is not None:
        return False
    queue.enqueue(
        CHECK,
        {
            "conversation_id": str(conversation_id),
            "key_number": number,
            "requested_by": requested_by,
        },
        session=db,
    )
    return True
