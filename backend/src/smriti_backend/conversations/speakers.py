"""Speaker display names: a person names an anonymous label ("Speaker 2" is
Priya). Never guessed (rule 3). Changing one rebuilds the meeting's search
chunks, which carry speaker names."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import AppJobQueue, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.models import SpeakerName
from smriti_backend.speaker_id.service import SpeakerEditError, rename
from smriti_backend.telemetry.router import Telemetry

router = APIRouter(tags=["conversations"])


class SpeakerNameIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)


class SpeakerNameOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    speaker_label: str
    display_name: str
    set_by: uuid.UUID | None
    updated_at: datetime


@router.get("/conversations/{conversation_id}/speakers", response_model=list[SpeakerNameOut])
def list_speaker_names(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[SpeakerName]:
    stmt = select(SpeakerName).where(SpeakerName.conversation_id == conversation.id)
    names = list(db.scalars(restrict_to_accessible(stmt, user, SpeakerName.conversation_id)))
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="speaker_names",
        resource_id=conversation.id,
        request=request,
    )
    db.commit()
    return names


@router.put(
    "/conversations/{conversation_id}/speakers/{speaker_label}", response_model=SpeakerNameOut
)
def name_speaker(
    speaker_label: str,
    body: SpeakerNameIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> SpeakerName:
    """Name a speaker label (editors): the speaker editor's rename (10.14), so it is
    audited, versioned, re-indexed and action points follow it."""
    try:
        result = rename(
            db, queue, conversation, speaker_label, user, display_name=body.display_name
        )
    except SpeakerEditError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    for event in result.events:
        telemetry.emit(event)
    row = db.get(SpeakerName, (conversation.id, speaker_label))
    assert row is not None
    return row
