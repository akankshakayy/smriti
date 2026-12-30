"""Pipeline status of a conversation, cancelling it, and queueing a failed or
cancelled stage again (transcription with a chosen provider)."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import AppJobQueue, AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import Conversation, Transcript, TranscriptKind
from smriti_backend.jobs import JobStatus
from smriti_backend.pipeline.cancel import cancel_pipeline
from smriti_backend.pipeline.status import (
    STAGES,
    PipelineState,
    StageState,
    latest_jobs,
    pipeline_state,
    stage_status,
)
from smriti_backend.remote_asr.health import health
from smriti_backend.remote_asr.service import REMOTE_STAGE
from smriti_backend.settings import Settings

router = APIRouter(tags=["pipeline"])


class StageOut(BaseModel):
    stage: str
    state: StageState
    job_id: uuid.UUID | None
    job_stage: str | None = None
    attempts: int
    max_attempts: int | None
    # Exception type and message of the last attempt, when it failed (or is being retried).
    error: str | None
    reason: str | None = None
    next_attempt_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    # "ai_usage_limit": waiting for the AI provider's usage limit to reset (10.19);
    # "indic_worker": waiting for the Indic worker, down since `waiting_since` (10.61).
    waiting_for: str | None = None
    waiting_until: datetime | None = None
    waiting_since: datetime | None = None


class PipelineStatusOut(BaseModel):
    conversation_id: uuid.UUID
    # running: poll again; anything else: the pipeline is not moving on its own.
    state: PipelineState
    stages: list[StageOut]
    # Speech recognizers a person may choose when queueing transcription again.
    providers: list[str] = []


def _status(
    db: DbSession,
    user: CurrentUser,
    conversation: ViewableConversation,
    settings: Settings,
) -> PipelineStatusOut:
    jobs = latest_jobs(db, user, conversation.id)
    stages = [stage_status(stage, jobs.get(stage)) for stage in STAGES]
    out = [StageOut(**vars(s)) for s in stages]
    for stage in out:
        # 10.61: a transcription waiting for a worker that is down says so.
        if (
            stage.stage == "transcribe"
            and stage.job_stage == REMOTE_STAGE
            and stage.state == StageState.PENDING
            and stage.waiting_for is None
        ):
            h = health(db, conversation.organization_id, settings)
            if h.state == "down":
                stage.waiting_for = "indic_worker"
                stage.waiting_since = h.down_since
    return PipelineStatusOut(
        conversation_id=conversation.id,
        state=pipeline_state(conversation.recording_completed_at is not None, stages),
        stages=out,
        providers=list(settings.asr_selectable),
    )


@router.get("/conversations/{conversation_id}/status", response_model=PipelineStatusOut)
def get_status(
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> PipelineStatusOut:
    """Each stage's state, attempts and last error; poll while `state` is running."""
    out = _status(db, user, conversation, settings)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="pipeline_status",
        resource_id=conversation.id,
        details={"state": out.state.value},
        request=request,
    )
    db.commit()
    return out


class CancelOut(BaseModel):
    conversation_id: uuid.UUID
    cancelled: list[dict[str, str]]


@router.post("/conversations/{conversation_id}/pipeline/cancel", response_model=CancelOut)
def cancel(
    conversation_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> CancelOut:
    """Stop the meeting's processing: its owner, or an admin of its organization
    (without reading any content). Pending and running stages become cancelled; a
    running one stops within seconds. 409 if nothing is pending or running."""
    meeting = db.get(Conversation, conversation_id)
    is_admin = (
        user.role == Role.ADMIN
        and meeting is not None
        and meeting.organization_id == user.organization_id
    )
    if meeting is None or not (is_admin or meeting.owner_id == user.id):
        visible = meeting is not None and db.scalar(
            restrict_to_accessible(
                select(Conversation.id).where(Conversation.id == conversation_id),
                user,
                Conversation.id,
            )
        )
        if not visible:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="conversation not found")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="only the owner or an admin can cancel processing"
        )
    db.execute(select(Conversation.id).where(Conversation.id == conversation_id).with_for_update())
    done = cancel_pipeline(db, conversation_id, user.id)
    if not done:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="nothing is pending or running")
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="pipeline",
        resource_id=conversation_id,
        details={
            "event": "cancelled",
            "as_admin": is_admin and meeting.owner_id != user.id,
            "jobs": [{"job_id": str(c.job_id), "stage": c.stage, "was": c.was} for c in done],
        },
        request=request,
    )
    db.commit()
    return CancelOut(
        conversation_id=conversation_id,
        cancelled=[{"job_id": str(c.job_id), "stage": c.stage, "was": c.was} for c in done],
    )


class RetryIn(BaseModel):
    # transcribe only: the speech recognizers to use, in order (else the default chain).
    providers: list[str] | None = None


def _latest_raw(db: DbSession, conversation_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(
        select(Transcript.id)
        .where(
            Transcript.conversation_id == conversation_id,
            Transcript.kind == TranscriptKind.RAW_ASR,
        )
        .order_by(Transcript.created_at.desc(), Transcript.id)
        .limit(1)
    )


@router.post(
    "/conversations/{conversation_id}/stages/{stage}/retry", response_model=PipelineStatusOut
)
def retry_stage(
    stage: str,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    settings: AppSettings,
    request: Request,
    body: RetryIn | None = None,
) -> PipelineStatusOut:
    """Queue a failed or cancelled stage again (editors). For transcribe, optionally
    with chosen providers; a transcript that already exists is kept and a new version
    is made next to it. 409 unless the stage's newest job failed or was cancelled."""
    if stage not in STAGES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"unknown stage {stage!r}")
    providers = body.providers if body else None
    if providers is not None:
        if stage != "transcribe":
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, detail="providers apply to transcribe only"
            )
        unknown = [p for p in providers if p not in settings.asr_selectable]
        if not providers or unknown:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"choose from {', '.join(settings.asr_selectable)}",
            )
    # Lock the conversation, then read its jobs in a new statement: a concurrent
    # retry waits here and then sees the job this one queued (under READ COMMITTED a
    # statement that started before that commit would not), so a double click never
    # becomes two jobs.
    db.execute(select(Conversation.id).where(Conversation.id == conversation.id).with_for_update())
    last = latest_jobs(db, user, conversation.id, level=AccessLevel.EDITOR).get(stage)
    if last is None or last.status not in (JobStatus.FAILED, JobStatus.CANCELLED):
        state = last.status.value if last else "not_started"
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"{stage} is {state}; only a failed or cancelled stage can be queued again",
        )
    if stage == "transcribe":
        payload: dict[str, object] = {
            "conversation_id": str(conversation.id),
            "replaces": str(raw) if (raw := _latest_raw(db, conversation.id)) else None,
        }
        if providers:
            payload["providers"] = providers
        job_id = queue.enqueue("transcribe", payload, session=db)
    else:
        job_id = queue.enqueue(last.stage, dict(last.payload), session=db)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="job",
        resource_id=job_id,
        details={
            "conversation_id": str(conversation.id),
            "stage": stage,
            "retry_of": str(last.id),
            "was": last.status.value,
            "providers": providers,
        },
        request=request,
    )
    db.flush()
    out = _status(db, user, conversation, settings)
    db.commit()
    return out
