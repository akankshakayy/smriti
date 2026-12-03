"""The transcript's script views, for anyone who can open the meeting (plan 10.29).

    GET  /conversations/{id}/scripts          what exists, and my chosen view
    PUT  /conversations/{id}/scripts/choice   remember my view for this meeting
    POST /conversations/{id}/translation      ask for the English machine translation

The text itself comes from `GET /conversations/{id}/segments?script=...`.
"""

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from smriti_backend.access.dependencies import ViewableConversation
from smriti_backend.api.deps import AppJobQueue, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.jobs import Job, JobStatus
from smriti_backend.scripts_view.models import Script, SegmentScript, TranscriptViewChoice, View
from smriti_backend.scripts_view.queue import TRANSLATE_STAGE, request_translation
from smriti_backend.scripts_view.service import current_segments

router = APIRouter(tags=["transcript scripts"])


class ScriptState(BaseModel):
    lines: int  # lines converted (any age; the segments API shows only current ones)
    converter: str | None


class ScriptsOut(BaseModel):
    lines: int  # current lines of the meeting
    roman: ScriptState
    english: ScriptState
    # The English view's newest request: none / waiting / running / ready / failed.
    translation: str
    choice: str  # my view for this meeting (default: roman)


def _state(db: DbSession, cid: object, script: Script) -> ScriptState:
    n, converter = db.execute(
        select(func.count(), func.max(SegmentScript.converter)).where(
            SegmentScript.conversation_id == cid, SegmentScript.script == script.value
        )
    ).one()
    return ScriptState(lines=n, converter=converter)


@router.get("/conversations/{conversation_id}/scripts", response_model=ScriptsOut)
def scripts(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> ScriptsOut:
    job = db.scalars(
        select(Job)
        .where(Job.conversation_id == conversation.id, Job.stage == TRANSLATE_STAGE)
        .order_by(Job.created_at.desc())
        .limit(1)
    ).first()
    english = _state(db, conversation.id, Script.ENGLISH)
    translation = "none"
    if job is not None:
        translation = {
            JobStatus.PENDING: "waiting",
            JobStatus.RUNNING: "running",
            JobStatus.SUCCEEDED: "ready",
        }.get(job.status, "failed")
    elif english.lines:
        translation = "ready"
    choice = db.scalar(
        select(TranscriptViewChoice.script).where(
            TranscriptViewChoice.user_id == user.id,
            TranscriptViewChoice.conversation_id == conversation.id,
        )
    )
    out = ScriptsOut(
        lines=len(current_segments(db, conversation.id)),
        roman=_state(db, conversation.id, Script.ROMAN),
        english=english,
        translation=translation,
        choice=choice or View.ROMAN.value,
    )
    record(db, actor_id=user.id, action=AuditAction.READ, resource_type="transcript_scripts",
           resource_id=conversation.id, request=request)  # fmt: skip
    db.commit()
    return out


class ChoiceIn(BaseModel):
    script: Literal["roman", "original", "english"]


@router.put("/conversations/{conversation_id}/scripts/choice", response_model=ChoiceIn)
def choose(
    body: ChoiceIn,
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> ChoiceIn:
    db.execute(
        insert(TranscriptViewChoice)
        .values(user_id=user.id, conversation_id=conversation.id, script=body.script)
        .on_conflict_do_update(
            index_elements=["user_id", "conversation_id"],
            set_={"script": body.script, "updated_at": datetime.now(UTC)},
        )
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="transcript_view_choice",
        resource_id=conversation.id,
        details={"script": body.script},
        request=request,
    )
    db.commit()
    return body


@router.post("/conversations/{conversation_id}/translation", status_code=status.HTTP_202_ACCEPTED)
def ask_translation(
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> dict[str, str | None]:
    """Queue the English machine translation (an AI stage: it waits while AI is
    switched off, and the cloud allow-list applies to it like to any LLM call)."""
    job_id = request_translation(db, queue, conversation.id)
    record(db, actor_id=user.id, action=AuditAction.CREATE, resource_type="transcript_translation",
           resource_id=conversation.id, details={"queued": job_id is not None},
           request=request)  # fmt: skip
    db.commit()
    return {"job_id": str(job_id) if job_id else None}
