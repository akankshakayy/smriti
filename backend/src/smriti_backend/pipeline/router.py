"""Pipeline status of a conversation, and retrying a failed stage."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.access.models import AccessLevel
from smriti_backend.api.deps import AppJobQueue, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import JobStatus
from smriti_backend.pipeline.status import (
    STAGES,
    PipelineState,
    StageState,
    latest_jobs,
    pipeline_state,
    stage_status,
)

router = APIRouter(tags=["pipeline"])


class StageOut(BaseModel):
    stage: str
    state: StageState
    job_id: uuid.UUID | None
    attempts: int
    max_attempts: int | None
    # Exception type and message of the last attempt, when it failed (or is being retried).
    error: str | None
    next_attempt_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None


class PipelineStatusOut(BaseModel):
    conversation_id: uuid.UUID
    # running: poll again; anything else: the pipeline is not moving on its own.
    state: PipelineState
    stages: list[StageOut]


def _status(
    db: DbSession, user: CurrentUser, conversation: ViewableConversation
) -> PipelineStatusOut:
    jobs = latest_jobs(db, user, conversation.id)
    stages = [stage_status(stage, jobs.get(stage)) for stage in STAGES]
    return PipelineStatusOut(
        conversation_id=conversation.id,
        state=pipeline_state(conversation.recording_completed_at is not None, stages),
        stages=[StageOut(**vars(s)) for s in stages],
    )


@router.get("/conversations/{conversation_id}/status", response_model=PipelineStatusOut)
def get_status(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> PipelineStatusOut:
    """Each stage's state, attempts and last error; poll while `state` is running."""
    out = _status(db, user, conversation)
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


@router.post(
    "/conversations/{conversation_id}/stages/{stage}/retry", response_model=PipelineStatusOut
)
def retry_stage(
    stage: str,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> PipelineStatusOut:
    """Queue a failed stage again (editors). 409 unless its newest job has failed."""
    if stage not in STAGES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"unknown stage {stage!r}")
    # Lock the conversation, then read its jobs in a new statement: a concurrent
    # retry waits here and then sees the job this one queued (under READ COMMITTED a
    # statement that started before that commit would not), so a double click never
    # becomes two jobs.
    db.execute(select(Conversation.id).where(Conversation.id == conversation.id).with_for_update())
    failed = latest_jobs(db, user, conversation.id, level=AccessLevel.EDITOR).get(stage)
    if failed is None or failed.status != JobStatus.FAILED:
        state = failed.status.value if failed else "not_started"
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"{stage} is {state}; only a failed stage can be retried",
        )
    job_id = queue.enqueue(stage, dict(failed.payload), session=db)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="job",
        resource_id=job_id,
        details={
            "conversation_id": str(conversation.id),
            "stage": stage,
            "retry_of": str(failed.id),
        },
        request=request,
    )
    db.flush()
    out = _status(db, user, conversation)
    db.commit()
    return out
