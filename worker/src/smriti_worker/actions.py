"""The `extract_actions` stage (plan 10.3): action points of the meeting's current
transcript version, after `summarize` (smriti_backend.actions.extraction)."""

import uuid

from sqlalchemy import String, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.assignment import assign_confirmed, notify_unconfirmed
from smriti_backend.actions.deadlines import set_default_deadlines
from smriti_backend.actions.extraction import Log, extract_actions
from smriti_backend.actions.models import ActionExtraction, ActionPoint
from smriti_backend.conversations.models import Conversation, Transcript
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.llm import LLMGateway
from smriti_backend.settings import Settings

STAGE = "extract_actions"


def run_extraction(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    gateway: LLMGateway,
    settings: Settings,
    queue: JobQueue | None = None,
) -> int | None:
    # Assignees only when named or the speaker is confirmed; else the owner is asked (10.4).
    return extract_actions(
        conversation_id,
        sessions,
        gateway,
        settings,
        assign_fn=assign_confirmed,
        after_store=_after_store,
        queue=queue,
    )


def _after_store(
    db: Session, conversation: Conversation, points: list[ActionPoint], log: Log
) -> None:
    notify_unconfirmed(db, conversation, points, log)  # plan 10.4
    set_default_deadlines(db, conversation, points, log)  # plan 10.5


def enqueue_missing(sessions: sessionmaker[Session], queue: JobQueue) -> list[uuid.UUID]:
    """Queue `extract_actions` for every meeting whose current version has no
    extraction and no such job waiting or running."""
    done = exists().where(ActionExtraction.transcript_id == Transcript.id)
    queued = exists().where(
        Job.stage == STAGE,
        Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        Job.payload["conversation_id"].astext == func.cast(Transcript.conversation_id, String),
    )
    with sessions.begin() as session:
        ids = list(
            session.scalars(
                select(Transcript.conversation_id)
                .where(Transcript.id.in_(current_transcript_ids()), ~done, ~queued)
                .distinct()
            )
        )
        for conversation_id in ids:
            queue.enqueue(STAGE, {"conversation_id": str(conversation_id)}, session=session)
    return ids


def enqueue_missing_follow_ups(sessions: sessionmaker[Session], queue: JobQueue) -> list[uuid.UUID]:
    """Queue `follow_up` for meetings whose current version has none yet."""
    from smriti_backend.actions.models import ActionFollowUp

    done = exists().where(ActionFollowUp.transcript_id == Transcript.id)
    queued = exists().where(
        Job.stage == "follow_up",
        Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        Job.payload["conversation_id"].astext == func.cast(Transcript.conversation_id, String),
    )
    with sessions.begin() as session:
        ids = list(
            session.scalars(
                select(Transcript.conversation_id)
                .where(Transcript.id.in_(current_transcript_ids()), ~done, ~queued)
                .distinct()
            )
        )
        for conversation_id in ids:
            queue.enqueue("follow_up", {"conversation_id": str(conversation_id)}, session=session)
    return ids


def enqueue_missing_evaluations(
    sessions: sessionmaker[Session], queue: JobQueue
) -> list[uuid.UUID]:
    """Queue `evaluate_summary` for current summaries not evaluated yet (plan 9.2)."""
    from smriti_backend.summaries.models import Summary

    queued = exists().where(
        Job.stage == "evaluate_summary",
        Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        Job.payload["conversation_id"].astext == func.cast(Summary.conversation_id, String),
    )
    with sessions.begin() as session:
        ids = list(
            session.scalars(
                select(Summary.conversation_id).where(
                    Summary.transcript_id.in_(current_transcript_ids()),
                    Summary.replaced_at.is_(None),
                    Summary.evaluated_at.is_(None),
                    ~queued,
                )
            )
        )
        for conversation_id in ids:
            queue.enqueue(
                "evaluate_summary", {"conversation_id": str(conversation_id)}, session=session
            )
    return ids
