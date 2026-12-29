"""What a running job is doing, for people waiting on it (plan 10.71): a step code and
"done of total" in `jobs.progress`. Codes and numbers only, never meeting content. A
failed write never fails the job."""

import logging
import uuid

from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus

logger = logging.getLogger(__name__)


def report(
    sessions: sessionmaker[Session],
    stage: str,
    conversation_id: uuid.UUID,
    step: str,
    done: int,
    total: int,
) -> None:
    """The meeting's running job of this stage (there is one at a time) is on part
    `done` of `total` of `step`."""
    try:
        with sessions.begin() as db:
            db.execute(
                update(Job)
                .where(
                    Job.stage == stage,
                    Job.conversation_id == conversation_id,
                    Job.status == JobStatus.RUNNING,
                )
                .values(progress={"step": step, "done": done, "total": total})
            )
    except SQLAlchemyError as exc:
        logger.warning("progress not written: %s", type(exc).__name__)
