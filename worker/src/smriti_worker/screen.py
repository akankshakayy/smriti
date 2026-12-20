"""The `screen` stage (plan 6.2, 6.3): PII spans and instruction flags of the
meeting's current transcript version, after diarization and before summarization
and indexing, so neither the LLM nor the search index ever sees unredacted PII.

    diarize -> screen -> summarize
                      -> index

Stores `pii_spans` and a `pii_screenings` row for the version (idempotent: a
re-run replaces them), audits it, then queues `summarize` and the re-index in
the same transaction. Raw transcripts are never changed.
"""

import logging
import uuid

from sqlalchemy import String, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation, Transcript
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.service import flag_transcript
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.pii.detect import DETECTOR_VERSION
from smriti_backend.pii.models import PiiScreening
from smriti_backend.pii.service import screen_transcript
from smriti_backend.scripts_view.queue import request_romanize
from smriti_backend.search.reindex import request_reindex

logger = logging.getLogger(__name__)
STAGE = "screen"


class ScreenInputError(Exception):
    """The meeting cannot be screened as it stands; retrying will not help."""


def screen_conversation(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    queue: JobQueue,
    keep_actions: bool = False,
) -> int:
    """`keep_actions` (a version chosen in Run again, 10.62): the meeting's tracked
    action points stay as they are, so extraction is not queued again (rewriting
    them as proposals is 10.63)."""
    with sessions.begin() as session:
        if session.get(Conversation, conversation_id) is None:
            raise ScreenInputError(f"conversation {conversation_id} not found")
        transcript_id = session.scalars(
            select(Transcript.id).where(
                Transcript.conversation_id == conversation_id,
                Transcript.id.in_(current_transcript_ids()),
            )
        ).first()
        if transcript_id is None:
            raise ScreenInputError(f"conversation {conversation_id} has no transcript")
        count = screen_transcript(session, conversation_id, transcript_id)
        # Lines that look like instructions to an AI (plan 6.3): flagged, never changed.
        flags = flag_transcript(session, conversation_id, transcript_id)
        record(
            session,
            actor_id=None,  # the pipeline, not a user
            action=AuditAction.CREATE,
            resource_type="pii_screening",
            resource_id=transcript_id,
            details={
                "conversation_id": str(conversation_id),
                "detector_version": DETECTOR_VERSION,
                "span_count": count,
                "instruction_flags": flags,
            },
        )
        # Summary and action points at the same time (10.25): extraction reads the
        # screened lines, not the summary, so it need not wait for it.
        for stage in ("summarize",) if keep_actions else ("summarize", "extract_actions"):
            queue.enqueue(stage, {"conversation_id": str(conversation_id)}, session=session)
        request_reindex(session, queue, conversation_id)
        request_romanize(session, queue, conversation_id)  # the Roman view (10.29)
    logger.info(
        "conversation %s: screened %s, %d PII span(s)", conversation_id, transcript_id, count
    )
    return count


def enqueue_missing(sessions: sessionmaker[Session], queue: JobQueue) -> list[uuid.UUID]:
    """Queue `screen` for every meeting whose current version was not screened by
    the current detector and has no screen job waiting or running."""
    screened = exists().where(
        PiiScreening.transcript_id == Transcript.id,
        PiiScreening.detector_version == DETECTOR_VERSION,
    )
    queued = exists().where(
        Job.stage == STAGE,
        Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        Job.payload["conversation_id"].astext == func.cast(Transcript.conversation_id, String),
    )
    with sessions.begin() as session:
        ids = list(
            session.scalars(
                select(Transcript.conversation_id)
                .where(Transcript.id.in_(current_transcript_ids()), ~screened, ~queued)
                .distinct()
            )
        )
        for conversation_id in ids:
            queue.enqueue(STAGE, {"conversation_id": str(conversation_id)}, session=session)
    return ids
