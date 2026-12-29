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
from smriti_backend.speaker_id.labels import naming_states
from smriti_backend.speaker_id.models import (
    MeetingAttendee,
    SpeakerEditKind,
    SpeakerMatchResult,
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


class MatchOut(BaseModel):
    """Why a speaker was or was not suggested (10.36). Numbers and names of enrolled
    candidates only (never a voiceprint)."""

    outcome: str  # suggested | unknown
    # not_enough_speech | too_faint | not_enrolled | ambiguous | mixed_voices
    reason: str | None
    message: str | None
    score: float | None
    second_score: float | None
    # ambiguous: the two people it could be
    could_be: list[str] = []
    threshold: float | None
    margin: float | None
    consistency: float | None
    clean_seconds: float
    total_seconds: float


MESSAGES = {
    "not_enough_speech": "Unknown: not enough clear speech to recognise the voice",
    "too_faint": "Unknown: too faint to recognise the voice",
    "not_enrolled": "Unknown: does not match anyone enrolled",
    "ambiguous": "Unknown: could be {a} or {b}",
    "mixed_voices": "Unknown: mixed voices, please split",
    "another_voice": "Unknown: the closest enrolled person fits another speaker better",
}


def latest_results(db: Session, conversation_id: uuid.UUID) -> dict[str, SpeakerMatchResult]:
    """The newest matching run's result per speaker."""
    newest = db.scalar(
        select(SpeakerMatchResult.run_id)
        .where(SpeakerMatchResult.conversation_id == conversation_id)
        .order_by(SpeakerMatchResult.created_at.desc())
        .limit(1)
    )
    if newest is None:
        return {}
    return {
        r.speaker_label: r
        for r in db.scalars(select(SpeakerMatchResult).where(SpeakerMatchResult.run_id == newest))
    }


def match_out(r: SpeakerMatchResult, names: dict[uuid.UUID, str]) -> MatchOut:
    could_be = (
        [names.get(r.best_user_id, "?"), names.get(r.second_user_id, "?")]
        if r.reason == "ambiguous" and r.best_user_id and r.second_user_id
        else []
    )
    message = MESSAGES.get(r.reason or "")
    if message and could_be:
        message = message.format(a=could_be[0], b=could_be[1])
    return MatchOut(
        outcome=r.outcome,
        reason=r.reason,
        message=message,
        score=round(r.best_score, 3) if r.best_score is not None else None,
        second_score=round(r.second_score, 3) if r.second_score is not None else None,
        could_be=could_be,
        threshold=r.threshold,
        margin=r.margin,
        consistency=r.consistency,
        clean_seconds=r.clean_seconds,
        total_seconds=r.total_seconds,
    )


class SpeakerOut(BaseModel):
    label: str
    source: str | None
    lines: int
    seconds: float
    # confirmed | not_enrolled | mixed (two people, 10.74) | unknown | unconfirmed |
    # me ("Me": the person who recorded). not_enrolled: a real person with no voiceprint
    # (10.43), maybe named for this meeting only.
    state: str
    name: str | None
    user_id: uuid.UUID | None
    # A confirmed person who has a voiceprint (the answer key's "enrolled"); None when
    # no Smriti user is named.
    enrolled: bool | None = None
    # 10.47: a typed name with no voiceprint: in how many meetings (that the viewer can
    # open) that name was given, and whether to suggest inviting them to enroll.
    named_meetings: int | None = None
    invite_suggested: bool = False
    suggestion: SuggestionOut | None
    # Other speakers matched to the same person: probably one speaker split in two.
    merge_with: list[str] = []
    # The newest voice matching result: suggested, or unknown with the reason (10.36).
    match: MatchOut | None = None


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
    last_edit = naming_states(db, meeting.base.id)
    voiced = set(
        db.scalars(
            select(VoiceProfile.user_id).where(
                VoiceProfile.user_id.in_([n.user_id for n in names.values() if n.user_id])
            )
        )
    )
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
    results = latest_results(db, conversation.id)
    wanted_users = {s.user_id for s in suggestions.values()} | {
        u for r in results.values() for u in (r.best_user_id, r.second_user_id) if u
    }
    users = {
        u.id: u.display_name or u.username
        for u in db.scalars(select(User).where(User.id.in_(wanted_users)))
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
        elif last_edit.get(label) == SpeakerEditKind.NOT_ENROLLED:
            state = "not_enrolled"  # a real person with no voiceprint (10.43)
        elif last_edit.get(label) == SpeakerEditKind.MIXED:
            state = "mixed"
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
                enrolled=(named.user_id in voiced) if named and named.user_id else None,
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
                match=match_out(results[label], users)
                if label in results and state == "unconfirmed"
                else None,
            )
        )
    return EditorOut(
        conversation_id=conversation.id,
        meeting_type=conversation.meeting_type,
        speakers=out,
        attendees=people,
        has_transcript=True,
    )


def editor_view(db: Session, conversation: Conversation, user: User | None = None) -> EditorOut:
    """The speaker editor, with the meeting's number of speakers (10.20) and, for the
    person looking, how often its typed names come back (10.47)."""
    from smriti_backend.settings import get_settings
    from smriti_backend.speaker_id.attendees import speaker_hint
    from smriti_backend.speaker_id.typed_names import name_key, recurring

    out = _editor_view(db, conversation)
    typed = [s for s in out.speakers if s.name and s.enrolled is not True and s.state != "me"]
    if user is not None and typed:
        counts = recurring(db, user, conversation.organization_id, [s.name or "" for s in typed])
        needed = get_settings().enroll_invite_after_meetings
        for s in typed:
            s.named_meetings = counts.get(name_key(s.name or ""), 0)
            s.invite_suggested = s.named_meetings >= needed
    out.expected_speakers = conversation.expected_speakers
    out.speakers_hint = speaker_hint(db, conversation)
    return out
