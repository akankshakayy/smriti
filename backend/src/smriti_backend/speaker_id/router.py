"""Attendees and the speaker editor API (plans 10.11, 10.13, 10.14).

Reading needs view access; every change needs edit access (owner or editor) on the
meeting (rule 4 via the access dependencies). Every read and change is audited
(rule 5); speaker changes go through `speaker_id.service`."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.api.deps import AppJobQueue, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.speaker_id import service
from smriti_backend.speaker_id.attendees import AttendeeError, AttendeeIn, add_attendee, rematch
from smriti_backend.speaker_id.editor import AttendeeOut, EditorOut, attendees, editor_view
from smriti_backend.speaker_id.models import MeetingAttendee
from smriti_backend.telemetry.router import Telemetry

router = APIRouter(tags=["speakers"])


def _audit(
    db: DbSession,
    user: CurrentUser,
    request: Request,
    action: AuditAction,
    cid: uuid.UUID,
    **d: object,
) -> None:
    record(
        db,
        actor_id=user.id,
        action=action,
        resource_type="meeting_attendees",
        resource_id=cid,
        details=d or None,
        request=request,
    )


@router.get("/conversations/{conversation_id}/attendees", response_model=list[AttendeeOut])
def list_attendees(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[AttendeeOut]:
    out = attendees(db, conversation.id)
    _audit(db, user, request, AuditAction.READ, conversation.id, count=len(out))
    db.commit()
    return out


@router.post(
    "/conversations/{conversation_id}/attendees",
    response_model=list[AttendeeOut],
    status_code=status.HTTP_201_CREATED,
)
def add_attendees(
    body: list[AttendeeIn],
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> list[AttendeeOut]:
    if not body or len(body) > 100:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="1 to 100 attendees")
    try:
        added = [a for a in (add_attendee(db, conversation, item, user) for item in body) if a]
    except AttendeeError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    rematched = rematch(db, queue, conversation.id) if added else False
    _audit(
        db,
        user,
        request,
        AuditAction.CREATE,
        conversation.id,
        added=[str(a.id) for a in added],
        users=sum(a.user_id is not None for a in added),
        rematched=rematched,
    )
    db.commit()
    return attendees(db, conversation.id)


@router.delete(
    "/conversations/{conversation_id}/attendees/{attendee_id}", response_model=list[AttendeeOut]
)
def remove_attendee(
    attendee_id: uuid.UUID,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> list[AttendeeOut]:
    row = db.get(MeetingAttendee, attendee_id)
    if row is None or row.conversation_id != conversation.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="attendee not found")
    db.delete(row)
    rematched = rematch(db, queue, conversation.id)
    _audit(
        db,
        user,
        request,
        AuditAction.DELETE,
        conversation.id,
        attendee_id=str(attendee_id),
        was_user=row.user_id is not None,
        rematched=rematched,
    )
    db.commit()
    return attendees(db, conversation.id)


# --- the speaker editor ---------------------------------------------------------------


@router.get("/conversations/{conversation_id}/speaker-editor", response_model=EditorOut)
def get_editor(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> EditorOut:
    out = editor_view(db, conversation)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="speaker_editor",
        resource_id=conversation.id,
        details={"speakers": len(out.speakers)},
        request=request,
    )
    db.commit()
    return out


class RenameIn(BaseModel):
    """A picked Smriti user, or a typed name."""

    user_id: uuid.UUID | None = None
    display_name: str | None = Field(default=None, max_length=200)


class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(accept|reject)$")


class MergeIn(BaseModel):
    into: str = Field(min_length=1, max_length=100)


class MoveIn(BaseModel):
    # None: the line starts a new speaker.
    to: str | None = Field(default=None, max_length=100)


def _apply(db: DbSession, telemetry: Telemetry, conversation: object, run: object) -> EditorOut:
    try:
        result = run()  # type: ignore[operator]
    except service.SpeakerEditError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    for event in result.events:
        telemetry.emit(event)  # after the commit, never blocking the request
    return editor_view(db, conversation)  # type: ignore[arg-type]


@router.post(
    "/conversations/{conversation_id}/speakers/{speaker_label}/name", response_model=EditorOut
)
def rename_speaker(
    speaker_label: str,
    body: RenameIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> EditorOut:
    return _apply(
        db,
        telemetry,
        conversation,
        lambda: service.rename(
            db,
            queue,
            conversation,
            speaker_label,
            user,
            display_name=body.display_name,
            user_id=body.user_id,
        ),
    )


@router.post(
    "/conversations/{conversation_id}/speakers/{speaker_label}/suggestion",
    response_model=EditorOut,
)
def decide_speaker_suggestion(
    speaker_label: str,
    body: DecisionIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> EditorOut:
    return _apply(
        db,
        telemetry,
        conversation,
        lambda: service.decide_suggestion(
            db, queue, conversation, speaker_label, body.decision == "accept", user
        ),
    )


@router.post(
    "/conversations/{conversation_id}/speakers/{speaker_label}/merge", response_model=EditorOut
)
def merge_speaker(
    speaker_label: str,
    body: MergeIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> EditorOut:
    return _apply(
        db,
        telemetry,
        conversation,
        lambda: service.merge(db, queue, conversation, speaker_label, body.into, user),
    )


@router.post(
    "/conversations/{conversation_id}/speakers/{speaker_label}/unknown", response_model=EditorOut
)
def speaker_unknown(
    speaker_label: str,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> EditorOut:
    return _apply(
        db,
        telemetry,
        conversation,
        lambda: service.mark_unknown(db, queue, conversation, speaker_label, user),
    )


@router.post(
    "/conversations/{conversation_id}/segments/{segment_id}/speaker", response_model=EditorOut
)
def move_segment(
    segment_id: uuid.UUID,
    body: MoveIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> EditorOut:
    return _apply(
        db,
        telemetry,
        conversation,
        lambda: service.move_line(db, queue, conversation, segment_id, body.to, user),
    )
