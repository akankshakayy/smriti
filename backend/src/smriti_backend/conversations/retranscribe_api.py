"""Re-transcribe fallback meetings with Sarvam (plan 4.11), one or many.

    POST /conversations/{id}/retranscribe     {"provider": "sarvam"}   owner or admin
    POST /admin/retranscribe                  {"conversation_ids": [...] | null}   admins
    GET  /admin/fallback-meetings             admins: meetings transcribed by a fallback

Uses the existing re-transcription flow: a `transcribe` job with `replaces` = the
newest raw version adds a new raw version next to it (rule 2: nothing is edited),
and diarize -> screen -> summarize -> ... follow on the new version. The job names
its provider (`providers: ["sarvam"]`), so it does not fall back again: if Sarvam
still cannot transcribe, the job fails with Sarvam's reason.

Sarvam is a cloud provider: only in development and only for meetings in
CLOUD_ALLOWED_RECORDINGS (rule 1); anything else is refused (409) with the reason.
Admins act on ids only (they get no meeting content by default); every request is
audited.
"""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend import cloud
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser, CurrentUser
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import Conversation, Transcript, TranscriptKind
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import get_job_queue
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus
from smriti_backend.settings import Settings

router = APIRouter(tags=["conversations"])

PROVIDER = "sarvam"


class RetranscribeIn(BaseModel):
    provider: Literal["sarvam"] = "sarvam"


class RetranscribeOut(BaseModel):
    conversation_id: uuid.UUID
    queued: bool
    job_id: uuid.UUID | None = None
    reason: str | None = None


class BulkIn(BaseModel):
    # None: every meeting whose current transcript came from a fallback.
    conversation_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)


class FallbackMeetingOut(BaseModel):
    conversation_id: uuid.UUID
    provider: str | None
    fallback_reason: str
    transcribed_at: datetime
    allowed_for_cloud: bool


def latest_raw(db: Session, conversation_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(
        select(Transcript.id)
        .where(
            Transcript.conversation_id == conversation_id,
            Transcript.kind == TranscriptKind.RAW_ASR,
        )
        .order_by(Transcript.created_at.desc())
        .limit(1)
    )


def refusal(db: Session, settings: Settings, conversation_id: uuid.UUID) -> str | None:
    """Why this meeting cannot be re-transcribed with Sarvam now (None: it can)."""
    if PROVIDER not in settings.asr_selectable:
        return "Sarvam is not configured (ASR_PROVIDERS)"
    try:
        cloud.check_allowed(
            settings,
            {conversation_id},
            what="Sarvam",
            allowed=cloud.allowed_meetings(db, settings),
        )
    except cloud.CloudNotAllowedError:
        if not cloud.is_development(settings):
            return "cloud providers are allowed only with ENVIRONMENT=development"
        return "not in the organization's cloud allow-list"
    if latest_raw(db, conversation_id) is None:
        return "no transcript yet: it is transcribed when the recording completes"
    busy = db.scalar(
        select(Job.id).where(
            Job.conversation_id == conversation_id,
            Job.stage == "transcribe",
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
    )
    if busy is not None:
        return "transcription is already queued or running"
    return None


def queue(db: Session, conversation_id: uuid.UUID) -> uuid.UUID:
    replaces = latest_raw(db, conversation_id)
    return get_job_queue().enqueue(
        "transcribe",
        {
            "conversation_id": str(conversation_id),
            "replaces": str(replaces),
            "providers": [PROVIDER],
        },
        session=db,
    )


@router.post("/conversations/{conversation_id}/retranscribe", response_model=RetranscribeOut)
def retranscribe(
    conversation_id: uuid.UUID,
    body: RetranscribeIn,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> RetranscribeOut:
    """Re-transcribe with Sarvam: the meeting's owner, or an admin (without reading
    any content). 409 with the reason when it cannot run now."""
    conversation = db.get(Conversation, conversation_id)
    # An admin only within their own organization (plan 22.1).
    is_admin = (
        user.role == Role.ADMIN
        and conversation is not None
        and conversation.organization_id == user.organization_id
    )
    if conversation is None or not (is_admin or conversation.owner_id == user.id):
        visible = conversation is not None and db.scalar(
            restrict_to_accessible(
                select(Conversation.id).where(Conversation.id == conversation_id),
                user,
                Conversation.id,
            )
        )
        if not visible:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="conversation not found")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="only the owner or an admin can re-transcribe"
        )
    reason = refusal(db, settings, conversation_id)
    if reason is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=reason)
    job_id = queue(db, conversation_id)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="retranscription",
        resource_id=conversation_id,
        details={"provider": body.provider, "job_id": str(job_id), "as_admin": is_admin},
        request=request,
    )
    db.commit()
    return RetranscribeOut(conversation_id=conversation_id, queued=True, job_id=job_id)


def _fallback_rows(db: Session, settings: Settings, admin: User) -> list[FallbackMeetingOut]:
    """The admin's organization's meetings only (plan 22.1)."""
    allowed = cloud.allowed_meetings(db, settings)
    rows = db.execute(
        select(
            Transcript.conversation_id,
            Transcript.provider,
            Transcript.fallback_reason,
            Transcript.created_at,
        )
        .where(
            Transcript.id.in_(current_transcript_ids()),
            Transcript.fallback_reason.is_not(None),
            Transcript.organization_id == admin.organization_id,
        )
        .order_by(Transcript.created_at.desc())
        .limit(500)
    ).all()
    return [
        FallbackMeetingOut(
            conversation_id=cid,
            provider=provider,
            fallback_reason=reason,
            transcribed_at=created,
            allowed_for_cloud=cid in allowed,
        )
        for cid, provider, reason, created in rows
    ]


@router.get("/admin/fallback-meetings", response_model=list[FallbackMeetingOut])
def fallback_meetings(
    admin: AdminUser, db: DbSession, settings: AppSettings, request: Request
) -> list[FallbackMeetingOut]:
    """Meetings whose current transcript did not come from the first provider."""
    rows = _fallback_rows(db, settings, admin)
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="fallback_meetings",
        details={"count": len(rows)},
        request=request,
    )
    db.commit()
    return rows


@router.post("/admin/retranscribe", response_model=list[RetranscribeOut])
def retranscribe_many(
    body: BulkIn, admin: AdminUser, db: DbSession, settings: AppSettings, request: Request
) -> list[RetranscribeOut]:
    """Re-transcribe many meetings with Sarvam (default: every fallback meeting). Each
    is queued or skipped with its reason."""
    ids = body.conversation_ids
    if ids is None:
        ids = [r.conversation_id for r in _fallback_rows(db, settings, admin)]
    out = []
    for cid in dict.fromkeys(ids):
        meeting = db.get(Conversation, cid)
        if meeting is None or meeting.organization_id != admin.organization_id:
            out.append(RetranscribeOut(conversation_id=cid, queued=False, reason="not found"))
            continue
        reason = refusal(db, settings, cid)
        if reason is not None:
            out.append(RetranscribeOut(conversation_id=cid, queued=False, reason=reason))
            continue
        job_id = queue(db, cid)
        record(
            db,
            actor_id=admin.id,
            action=AuditAction.CREATE,
            resource_type="retranscription",
            resource_id=cid,
            details={"provider": PROVIDER, "job_id": str(job_id), "as_admin": True, "bulk": True},
            request=request,
        )
        out.append(RetranscribeOut(conversation_id=cid, queued=True, job_id=job_id))
    db.commit()
    return out
