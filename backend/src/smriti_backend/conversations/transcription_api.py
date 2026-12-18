"""Choosing the speech recognizer of a meeting (plan 10.61): no silent fallback.

    GET  /conversations/{id}/transcription/models    viewers: what can run now, and why not
    POST /conversations/{id}/transcription/use-model  editors: {"provider"}: a meeting
         waiting for the Indic worker (or whose transcription failed or was cancelled)
         is transcribed with the chosen model now; the waiting job is cancelled
    GET  /transcription/health                        signed in: is the Indic worker up

A new raw version is always made next to the existing one (rule 2). Every choice is
audited (provider only).
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.api.deps import AppJobQueue, AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.models import Conversation
from smriti_backend.conversations.retranscribe_api import latest_raw
from smriti_backend.conversations.transcription_models import choice, choices
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus
from smriti_backend.remote_asr.health import health
from smriti_backend.remote_asr.service import REMOTE_STAGE

router = APIRouter(tags=["conversations"])

TRANSCRIBE_STAGES = ("transcribe", REMOTE_STAGE, "ingest_transcription")


class ModelOut(BaseModel):
    provider: str
    label: str
    available: bool
    default: bool
    reason: str | None = None
    down_since: datetime | None = None
    cloud: bool = False


class UseModelIn(BaseModel):
    provider: str


class UseModelOut(BaseModel):
    conversation_id: uuid.UUID
    job_id: uuid.UUID
    provider: str
    cancelled_jobs: int


class HealthOut(BaseModel):
    # "up", "down" or "not_used"
    indic_worker: str
    down_since: datetime | None = None


@router.get("/transcription/health", response_model=HealthOut)
def transcription_health(user: CurrentUser, db: DbSession, settings: AppSettings) -> HealthOut:
    """For the app's banner: is this organization's Indic worker up (no meeting data)."""
    h = health(db, user.organization_id, settings)
    return HealthOut(indic_worker=h.state, down_since=h.down_since)


@router.get("/conversations/{conversation_id}/transcription/models", response_model=list[ModelOut])
def transcription_models(
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> list[ModelOut]:
    out = [ModelOut(**vars(c)) for c in choices(db, conversation, settings)]
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="transcription_models",
        resource_id=conversation.id,
        details={"available": [m.provider for m in out if m.available]},
        request=request,
    )
    db.commit()
    return out


@router.post("/conversations/{conversation_id}/transcription/use-model", response_model=UseModelOut)
def use_model(
    body: UseModelIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    settings: AppSettings,
    request: Request,
) -> UseModelOut:
    """Transcribe a waiting, failed or cancelled meeting with the chosen model now.
    409 while a transcription is actually running; 422 for a model that is not
    available (with the reason)."""
    picked = choice(db, conversation, settings, body.provider)
    if picked is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="unknown model")
    if not picked.available:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=picked.reason)
    if conversation.recording_completed_at is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="the recording is not complete yet")
    # One choice at a time per meeting (a double click is one job).
    db.execute(select(Conversation.id).where(Conversation.id == conversation.id).with_for_update())
    jobs = db.scalars(
        select(Job).where(
            Job.conversation_id == conversation.id,
            Job.stage.in_(TRANSCRIBE_STAGES),
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
    ).all()
    if any(j.status == JobStatus.RUNNING for j in jobs):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="a transcription is running now")
    if any(j.stage != REMOTE_STAGE or j.payload.get("live") for j in jobs):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="a transcription is already queued")
    for job in jobs:
        job.transition(JobStatus.CANCELLED)
        job.finished_at = datetime.now(UTC)
        job.cancelled_by = user.id
        job.lease_token = job.lease_expires_at = None
        job.last_error = f"replaced by {body.provider}, chosen by a person"
    raw = latest_raw(db, conversation.id)
    replaces = next((j.payload.get("replaces") for j in jobs if j.payload.get("replaces")), None)
    job_id = queue.enqueue(
        "transcribe",
        {
            "conversation_id": str(conversation.id),
            "replaces": replaces or (str(raw) if raw else None),
            "providers": [body.provider],
            "chosen_by": str(user.id),
        },
        session=db,
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="job",
        resource_id=job_id,
        details={
            "conversation_id": str(conversation.id),
            "stage": "transcribe",
            "provider": body.provider,
            "cancelled": [str(j.id) for j in jobs],
            "chosen": True,
        },
        request=request,
    )
    db.commit()
    return UseModelOut(
        conversation_id=conversation.id,
        job_id=job_id,
        provider=body.provider,
        cancelled_jobs=len(jobs),
    )
