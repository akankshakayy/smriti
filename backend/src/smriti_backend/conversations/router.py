import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from smriti_backend.access.dependencies import OwnedConversation, ViewableConversation
from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    TranscriptSegment,
)

router = APIRouter(tags=["conversations"])


class CreateConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    meeting_type: MeetingType


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    owner_id: uuid.UUID
    meeting_type: MeetingType
    created_at: datetime
    recording_completed_at: datetime | None


class SegmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    transcript_id: uuid.UUID
    source: TrackSource | None
    speaker_label: str | None
    language: str | None
    start_ms: int
    end_ms: int
    text: str


class ShareRequest(BaseModel):
    user_id: uuid.UUID
    level: AccessLevel = AccessLevel.VIEWER


class ShareOut(BaseModel):
    conversation_id: uuid.UUID
    user_id: uuid.UUID
    level: AccessLevel


@router.post("/conversations", response_model=ConversationOut, status_code=201)
def create_conversation(
    body: CreateConversationRequest, user: CurrentUser, db: DbSession, request: Request
) -> ConversationOut:
    conversation = Conversation(title=body.title, owner_id=user.id, meeting_type=body.meeting_type)
    db.add(conversation)
    db.flush()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="conversation",
        resource_id=conversation.id,
        details={"meeting_type": body.meeting_type.value},
        request=request,
    )
    db.commit()
    return ConversationOut.model_validate(conversation)


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(user: CurrentUser, db: DbSession, request: Request) -> list[ConversationOut]:
    stmt = select(Conversation).order_by(Conversation.created_at.desc())
    conversations = db.scalars(restrict_to_accessible(stmt, user, Conversation.id)).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="conversation",
        details={"listed": [str(c.id) for c in conversations]},
        request=request,
    )
    db.commit()
    return [ConversationOut.model_validate(c) for c in conversations]


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
def get_conversation(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> ConversationOut:
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="conversation",
        resource_id=conversation.id,
        request=request,
    )
    db.commit()
    return ConversationOut.model_validate(conversation)


@router.get("/conversations/{conversation_id}/segments", response_model=list[SegmentOut])
def list_segments(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[SegmentOut]:
    stmt = (
        select(TranscriptSegment)
        .where(TranscriptSegment.conversation_id == conversation.id)
        .order_by(TranscriptSegment.start_ms)
    )
    segments = db.scalars(
        restrict_to_accessible(stmt, user, TranscriptSegment.conversation_id)
    ).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="transcript",
        resource_id=conversation.id,
        details={"segment_count": len(segments)},
        request=request,
    )
    db.commit()
    return [SegmentOut.model_validate(s) for s in segments]


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@router.get("/search", response_model=list[SegmentOut])
def search_segments(
    user: CurrentUser,
    db: DbSession,
    request: Request,
    q: Annotated[str, Query(min_length=2, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[SegmentOut]:
    """Keyword search over transcript segments the user can access."""
    stmt = (
        select(TranscriptSegment)
        .where(TranscriptSegment.text.ilike(_like_pattern(q), escape="\\"))
        .order_by(TranscriptSegment.conversation_id, TranscriptSegment.start_ms)
        .limit(limit)
    )
    segments = db.scalars(
        restrict_to_accessible(stmt, user, TranscriptSegment.conversation_id)
    ).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="search",
        details={"query": q, "segment_ids": [str(s.id) for s in segments]},
        request=request,
    )
    db.commit()
    return [SegmentOut.model_validate(s) for s in segments]


@router.post("/conversations/{conversation_id}/shares", response_model=ShareOut)
def share_conversation(
    body: ShareRequest,
    conversation: OwnedConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> ShareOut:
    if body.level == AccessLevel.OWNER:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="cannot share ownership")
    if body.user_id == conversation.owner_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="user already owns it")
    target = db.get(User, body.user_id)
    if target is None or not target.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="user not found")

    db.execute(
        insert(ConversationAccess)
        .values(
            conversation_id=conversation.id,
            user_id=target.id,
            level=body.level,
            granted_by=user.id,
        )
        .on_conflict_do_update(
            index_elements=["conversation_id", "user_id"],
            set_={"level": body.level, "granted_by": user.id},
        )
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.SHARE,
        resource_type="conversation",
        resource_id=conversation.id,
        details={"user_id": str(target.id), "level": body.level.value},
        request=request,
    )
    db.commit()
    return ShareOut(conversation_id=conversation.id, user_id=target.id, level=body.level)


@router.delete("/conversations/{conversation_id}/shares/{user_id}", status_code=204)
def revoke_share(
    user_id: uuid.UUID,
    conversation: OwnedConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> None:
    grant = db.scalars(
        select(ConversationAccess).where(
            ConversationAccess.conversation_id == conversation.id,
            ConversationAccess.user_id == user_id,
        )
    ).first()
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="no such share")
    db.delete(grant)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.SHARE,
        resource_type="conversation",
        resource_id=conversation.id,
        details={"user_id": str(user_id), "revoked": True},
        request=request,
    )
    db.commit()
