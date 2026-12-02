"""What the speaker editor shows for one meeting (plans 10.13, 10.14): each speaker
with its lines and speech, its confirmed name or "unknown", the open suggestion
(name and score, only an attendee above the threshold), merge hints (several speakers
matched to the same person), and the attendees. Never a voiceprint."""

import uuid
from collections import defaultdict

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation, MeetingType, SpeakerName
from smriti_backend.speaker_id.models import (
    MeetingAttendee,
    SpeakerEdit,
    SpeakerEditKind,
    SpeakerSuggestion,
    SuggestionStatus,
    VoiceProfile,
)
from smriti_backend.speaker_id.service import MIC_LABEL, SpeakerEditError, load_meeting


class SuggestionOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    name: str
    score: float
    threshold: float


class SpeakerOut(BaseModel):
    label: str
    source: str | None
    lines: int
    seconds: float
    # confirmed | unknown | unconfirmed | me ("Me": the person who recorded)
    state: str
    name: str | None
    user_id: uuid.UUID | None
    suggestion: SuggestionOut | None
    # Other speakers matched to the same person: probably one speaker split in two.
    merge_with: list[str] = []


class AttendeeOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID | None
    display_name: str
    # Has a voiceprint (so can be suggested); the voiceprint itself is never shown.
    enrolled: bool


class EditorOut(BaseModel):
    conversation_id: uuid.UUID
    meeting_type: MeetingType
    speakers: list[SpeakerOut]
    attendees: list[AttendeeOut]
    has_transcript: bool
    # How many people spoke, as set on the meeting (10.20), and the target diarization
    # uses (that number, else the attendees when 2 or more).
    expected_speakers: int | None = None
    speakers_hint: int | None = None


def attendees(db: Session, conversation_id: uuid.UUID) -> list[AttendeeOut]:
    rows = db.execute(
        select(MeetingAttendee, VoiceProfile.user_id)
        .outerjoin(VoiceProfile, VoiceProfile.user_id == MeetingAttendee.user_id)
        .where(MeetingAttendee.conversation_id == conversation_id)
        .order_by(MeetingAttendee.created_at, MeetingAttendee.display_name)
    ).all()
    return [
        AttendeeOut(
            id=a.id, user_id=a.user_id, display_name=a.display_name, enrolled=enrolled is not None
        )
        for a, enrolled in rows
    ]


def _editor_view(db: Session, conversation: Conversation) -> EditorOut:
    people = attendees(db, conversation.id)
    try:
        meeting = load_meeting(db, conversation)
    except SpeakerEditError:
        return EditorOut(
            conversation_id=conversation.id,
            meeting_type=conversation.meeting_type,
            speakers=[],
            attendees=people,
            has_transcript=False,
        )
    names = {
        n.speaker_label: n
        for n in db.scalars(
            select(SpeakerName).where(SpeakerName.conversation_id == conversation.id)
        )
    }
    last_edit: dict[str, SpeakerEditKind] = {}
    for label, kind in db.execute(
        select(SpeakerEdit.speaker_label, SpeakerEdit.kind)
        .where(SpeakerEdit.conversation_id == conversation.id)
        .order_by(SpeakerEdit.created_at)
    ):
        last_edit[label] = kind
    suggestions = {
        s.speaker_label: s
        for s in db.scalars(
            select(SpeakerSuggestion)
            .where(
                SpeakerSuggestion.conversation_id == conversation.id,
                SpeakerSuggestion.status == SuggestionStatus.PENDING,
            )
            .order_by(SpeakerSuggestion.created_at)
        )
    }
    users = {
        u.id: u.display_name or u.username
        for u in db.scalars(
            select(User).where(User.id.in_({s.user_id for s in suggestions.values()}))
        )
    }
    by_person: dict[uuid.UUID, list[str]] = defaultdict(list)
    for label, s in suggestions.items():
        by_person[s.user_id].append(label)
    for label, n in names.items():
        if n.user_id and label in meeting.all_labels():
            by_person[n.user_id].append(label)
    out = []
    for label in meeting.all_labels():
        lines = meeting.lines_of(label)
        named = names.get(label)
        if label == MIC_LABEL:  # the person who recorded (as in actions.assignment)
            state = "me"
        elif named is not None:
            state = "confirmed"
        elif last_edit.get(label) == SpeakerEditKind.UNKNOWN:
            state = "unknown"
        else:
            state = "unconfirmed"
        s = suggestions.get(label) if state in ("unconfirmed",) else None
        person = s.user_id if s else (named.user_id if named else None)
        out.append(
            SpeakerOut(
                label=label,
                source=meeting.source_of(label).value if meeting.source_of(label) else None,
                lines=len(lines),
                seconds=round(sum(x.end_ms - x.start_ms for x in lines) / 1000, 1),
                state=state,
                name=named.display_name if named else None,
                user_id=named.user_id if named else None,
                suggestion=SuggestionOut(
                    id=s.id,
                    user_id=s.user_id,
                    name=users.get(s.user_id, "?"),
                    score=round(s.score, 3),
                    threshold=s.threshold,
                )
                if s
                else None,
                merge_with=sorted(
                    {x for x in by_person.get(person, []) if x != label} if person else set()
                ),
            )
        )
    return EditorOut(
        conversation_id=conversation.id,
        meeting_type=conversation.meeting_type,
        speakers=out,
        attendees=people,
        has_transcript=True,
    )


def editor_view(db: Session, conversation: Conversation) -> EditorOut:
    """The speaker editor, with the meeting's number of speakers (10.20)."""
    from smriti_backend.speaker_id.attendees import speaker_hint

    out = _editor_view(db, conversation)
    out.expected_speakers = conversation.expected_speakers
    out.speakers_hint = speaker_hint(db, conversation)
    return out
