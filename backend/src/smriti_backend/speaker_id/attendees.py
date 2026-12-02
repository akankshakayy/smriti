"""Meeting attendees (plan 10.11): typed when a meeting is recorded or uploaded,
editable afterwards by the owner and editors. The owner is always an attendee (the
mic track of an online meeting is them). Only attendees who are Smriti users with a
voiceprint can ever be suggested as a speaker; a change re-runs the matching."""

import uuid

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation, Transcript, TranscriptKind
from smriti_backend.jobs import JobQueue
from smriti_backend.speaker_id.models import MeetingAttendee

MATCH_STAGE = "identify_speakers"


class AttendeeIn(BaseModel):
    """A Smriti user (by id) or a guest (by name)."""

    user_id: uuid.UUID | None = None
    display_name: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def one_of(self) -> "AttendeeIn":
        if self.user_id is None and not (self.display_name and self.display_name.strip()):
            raise ValueError("an attendee needs a user or a name")
        return self


class AttendeeError(ValueError):
    pass


def add_attendee(
    db: Session, conversation: Conversation, item: AttendeeIn, actor: User
) -> MeetingAttendee | None:
    """Add one (None if that user is already an attendee). The caller audits."""
    name = (item.display_name or "").strip()
    if item.user_id is not None:
        person = db.get(User, item.user_id)
        if (
            person is None
            or not person.is_active
            or person.organization_id != conversation.organization_id
        ):
            raise AttendeeError("no such user")
        exists = db.scalars(
            select(MeetingAttendee).where(
                MeetingAttendee.conversation_id == conversation.id,
                MeetingAttendee.user_id == person.id,
            )
        ).first()
        if exists is not None:
            return None
        name = name or person.display_name or person.username
    row = MeetingAttendee(
        conversation_id=conversation.id, user_id=item.user_id, display_name=name, added_by=actor.id
    )
    db.add(row)
    db.flush()
    return row


def add_initial(
    db: Session, conversation: Conversation, items: list[AttendeeIn], actor: User
) -> list[MeetingAttendee]:
    """At recording/upload: the owner plus the typed attendees."""
    added = [add_attendee(db, conversation, AttendeeIn(user_id=conversation.owner_id), actor)]
    added += [add_attendee(db, conversation, item, actor) for item in items]
    return [a for a in added if a is not None]


def rematch(db: Session, queue: JobQueue, conversation_id: uuid.UUID) -> bool:
    """Re-run speaker matching after the attendees changed (if there is a diarized
    version to match). In the caller's transaction."""
    diarized = db.scalars(
        select(Transcript.id).where(
            Transcript.conversation_id == conversation_id,
            Transcript.kind == TranscriptKind.DIARIZED,
        )
    ).first()
    if diarized is None:
        return False
    queue.enqueue(MATCH_STAGE, {"conversation_id": str(conversation_id)}, session=db)
    return True


def speaker_hint(db: Session, conversation: Conversation) -> int | None:
    """How many people spoke (plan 10.20), a target for diarization: the meeting's
    `expected_speakers`, else its attendee count when there are 2 or more."""
    from sqlalchemy import func

    if conversation.expected_speakers:
        return conversation.expected_speakers
    attendees = db.scalar(
        select(func.count())
        .select_from(MeetingAttendee)
        .where(MeetingAttendee.conversation_id == conversation.id)
    )
    return int(attendees) if attendees and attendees >= 2 else None
