"""Speaker display names: a person names an anonymous label ("Speaker 2" is
Priya). Never guessed (rule 3). Changing one rebuilds the meeting's search
chunks, which carry speaker names."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.actions.assignment import fill_confirmed
from smriti_backend.api.deps import AppJobQueue, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.models import SpeakerName
from smriti_backend.search.reindex import request_reindex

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
    request: Request,
) -> SpeakerName:
    """Name a speaker label (editors). Re-indexes the meeting for search."""
    stmt = select(SpeakerName).where(
        SpeakerName.conversation_id == conversation.id, SpeakerName.speaker_label == speaker_label
    )
    row = db.scalars(
        restrict_to_accessible(stmt, user, SpeakerName.conversation_id, AccessLevel.EDITOR)
    ).first()
    old = row.display_name if row else None
    if row is None:
        row = SpeakerName(
            conversation_id=conversation.id,
            speaker_label=speaker_label,
            display_name=body.display_name,
            set_by=user.id,
        )
        db.add(row)
    else:
        row.display_name = body.display_name
        row.set_by = user.id
    request_reindex(db, queue, conversation.id)
    # Action points waiting on this speaker get their assignee (plan 10.4).
    filled = fill_confirmed(db, conversation.id, speaker_label, body.display_name, user)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="speaker_name",
        resource_id=conversation.id,
        details={
            "label": speaker_label,
            "from": old,
            "to": body.display_name,
            "assignees_filled": filled,
        },
        request=request,
    )
    db.commit()
    return row
