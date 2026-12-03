"""Live transcription, app side (plan 10.23).

With LIVE_TRANSCRIPTION on, the first chunk of a recording part starts a live remote
job for the Indic worker (the same rules as `smriti_worker.remote.delegate`: indic_worker
first in the chain, the operator organization's meeting, a worker alive). The worker
holds it for the whole meeting, reads the chunks as they arrive and, when the recording
is completed, sends a normal result for that part. The `transcribe` job queued by
`complete` then leaves the part to it (`active_live_job`). If the live job does not
happen or stops (worker down, cancelled), `transcribe` runs as for any recording.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation, Transcript, TranscriptKind
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.orgs.config import operator
from smriti_backend.remote_asr.service import (
    INGEST_STAGE,
    PROVIDER,
    REMOTE_STAGE,
    job_parts,
    queue_remote,
    worker_alive,
)
from smriti_backend.settings import Settings

ACTIVE = (JobStatus.PENDING, JobStatus.RUNNING)


def active_live_job(db: Session, conversation_id: uuid.UUID, part: int) -> Job | None:
    """The live job transcribing this recording part, while it is pending or running."""
    jobs = db.scalars(
        select(Job).where(
            Job.conversation_id == conversation_id,
            Job.stage == REMOTE_STAGE,
            Job.status.in_(ACTIVE),
        )
    ).all()
    return next((j for j in jobs if j.payload.get("live") and job_parts(j.payload) == [part]), None)


# Live jobs one recording part may get: a lost one (a worker that did not know live
# jobs, a crash) is replaced on the next chunk, but a failing worker cannot loop.
MAX_LIVE_JOBS = 3


def live_jobs_of(db: Session, conversation_id: uuid.UUID, part: int) -> int:
    """How many live jobs were ever queued for this recording part (any outcome)."""
    jobs = db.scalars(
        select(Job).where(Job.conversation_id == conversation_id, Job.stage == REMOTE_STAGE)
    ).all()
    return sum(1 for j in jobs if j.payload.get("live") and job_parts(j.payload) == [part])


def _earlier_running(db: Session, conversation_id: uuid.UUID) -> bool:
    return (
        db.scalar(
            select(Job.id)
            .where(
                Job.conversation_id == conversation_id,
                Job.stage.in_(("transcribe", REMOTE_STAGE, INGEST_STAGE)),
                Job.status.in_(ACTIVE),
            )
            .limit(1)
        )
        is not None
    )


def start_live(
    db: Session, queue: JobQueue, conversation: Conversation, part: int, settings: Settings
) -> uuid.UUID | None:
    """Queue the live job for this part if live transcription applies (in the
    caller's transaction); None when it does not."""
    chain = list(settings.asr_chain)
    if not settings.live_transcription or not chain or chain[0] != PROVIDER:
        return None
    if conversation.recording_completed_at is not None:
        return None  # finished: the normal transcription takes it
    if active_live_job(db, conversation.id, part) is not None:
        return None  # already being transcribed live
    if live_jobs_of(db, conversation.id, part) >= MAX_LIVE_JOBS:
        return None
    if conversation.organization_id != operator(db).id:
        return None  # Indic-Transcribe: Eko's own use only
    if not worker_alive(db, conversation.organization_id, settings):
        return None
    base = None
    if part > 0:
        if _earlier_running(db, conversation.id):
            return None  # the earlier audio is still being transcribed: no live part
        base = db.scalar(
            select(Transcript.id)
            .where(
                Transcript.conversation_id == conversation.id,
                Transcript.kind == TranscriptKind.RAW_ASR,
            )
            .order_by(Transcript.created_at.desc())
            .limit(1)
        )
    fallbacks = [p for p in chain if p != PROVIDER]
    job_id = queue_remote(
        db, queue, conversation.id, None, fallbacks, settings, parts=[part], base=base, live=True
    )
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="job",
        resource_id=job_id,
        details={"conversation_id": str(conversation.id), "stage": REMOTE_STAGE,
                 "live": True, "part": part},
    )  # fmt: skip
    return job_id
