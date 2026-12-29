"""The speaker editor (plan 10.14): rename a speaker, accept or reject a suggestion,
merge speakers, move one line to another speaker, mark a speaker as unknown or as a
person who is not enrolled (10.43; optionally named for that meeting only, 10.47).

Every change:
- is a `speaker_edits` row on the meeting's `corrected` transcript version (created
  on the first edit, as for text corrections); moves and merges add
  `segment_speaker_overrides` (raw and diarized rows never change, rule 2);
- is audited, and emitted as `speaker_edited` telemetry (kind only);
- settles the label's pending suggestion and records whether it was right
  (`outcome`, the eval of 10.15; `speaker_suggestion_decided` telemetry);
- re-checks the assignees of action points that rest on the affected lines and
  notifies the people whose assignment changed (`actions_follow`);
- re-indexes the meeting (search chunks carry speakers).
A wrong suggestion becomes a negative example (10.38: a higher bar next time for that
person or pair). A confirmed name for an ENROLLED person queues `learn_voice` (their
voiceprint is refined from this meeting's clean speech; only owners and editors reach
these operations, so only they teach); nobody else ever gets a voiceprint, but someone named in
ENROLL_INVITE_AFTER_MEETINGS meetings is invited to enroll. Suggestions alone never
assign anything (rule 3).
The caller commits.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.conversations.corrections import corrected_version
from smriti_backend.conversations.models import (
    Conversation,
    SpeakerName,
    TrackSource,
    Transcript,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import for_channel
from smriti_backend.jobs import JobQueue
from smriti_backend.notifications.models import Notification
from smriti_backend.speaker_id.labels import effective_labels, naming_states
from smriti_backend.speaker_id.models import (
    EnrollInvite,
    MeetingAttendee,
    NegativeKind,
    SegmentSpeakerOverride,
    SpeakerEdit,
    SpeakerEditKind,
    SpeakerSuggestion,
    SuggestionOutcome,
    SuggestionStatus,
    VoiceProfile,
)
from smriti_backend.speaker_id.negatives import record_negative
from smriti_backend.telemetry import Event, EventType

MIC_LABEL = "Me"
LEARN_STAGE = "learn_voice"
INVITE_KIND = "invite_to_enroll"


class SpeakerEditError(ValueError):
    """The change is not possible (unknown label, other track, ...): 409/422."""


@dataclass
class Meeting:
    """The current version's lines with their speakers as corrected."""

    conversation: Conversation
    base: Transcript
    segments: list[TranscriptSegment]
    labels: dict[uuid.UUID, str | None]

    def lines_of(self, label: str) -> list[TranscriptSegment]:
        return [s for s in self.segments if self.labels[s.id] == label]

    def source_of(self, label: str) -> TrackSource | None:
        sources = {s.source for s in self.lines_of(label)}
        return next(iter(sources)) if len(sources) == 1 else None

    def all_labels(self) -> list[str]:
        return sorted({lb for lb in self.labels.values() if lb}, key=_label_order)


def _label_order(label: str) -> tuple[int, int, str]:
    if label == MIC_LABEL:
        return (0, 0, label)
    number = label.rsplit(" ", 1)[-1]
    return (1, int(number), label) if number.isdigit() else (2, 0, label)


def load_meeting(db: Session, conversation: Conversation) -> Meeting:
    base = db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == conversation.id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()
    if base is None:
        raise SpeakerEditError("this meeting has no transcript yet")
    segments = list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == base.id)
            .order_by(TranscriptSegment.start_ms, TranscriptSegment.source)
        )
    )
    return Meeting(conversation, base, segments, effective_labels(db, segments))


@dataclass
class EditResult:
    edit: SpeakerEdit
    assignees_changed: int = 0
    events: list[Event] = field(default_factory=list)
    # 10.38: the kind of negative example this edit recorded, if any.
    negative_example: str | None = None


# --- the operations -----------------------------------------------------------------


def _check_label(meeting: Meeting, label: str) -> None:
    if label not in meeting.all_labels():
        raise SpeakerEditError(f"no speaker {label!r} in this meeting")


def _check_not_me(meeting: Meeting, label: str) -> None:
    if label == MIC_LABEL:
        raise SpeakerEditError('"Me" is the person who recorded the meeting')


def _edit(
    db: Session,
    meeting: Meeting,
    kind: SpeakerEditKind,
    label: str,
    actor: User,
    **details: object,
) -> SpeakerEdit:
    version = corrected_version(db, meeting.base)
    row = SpeakerEdit(
        transcript_id=version.id,
        conversation_id=meeting.conversation.id,
        kind=kind,
        speaker_label=label,
        details={k: v for k, v in details.items() if v is not None},
        edited_by=actor.id,
    )
    db.add(row)
    db.flush()
    return row


def _pending(db: Session, conversation_id: uuid.UUID, label: str) -> SpeakerSuggestion | None:
    return db.scalars(
        select(SpeakerSuggestion)
        .where(
            SpeakerSuggestion.conversation_id == conversation_id,
            SpeakerSuggestion.speaker_label == label,
            SpeakerSuggestion.status == SuggestionStatus.PENDING,
        )
        .order_by(SpeakerSuggestion.created_at.desc())
    ).first()


def _settle(
    suggestion: SpeakerSuggestion,
    status: SuggestionStatus,
    outcome: SuggestionOutcome | None,
    actor: User,
    result: EditResult,
    *,
    negative: NegativeKind | None = None,
    actual_user_id: uuid.UUID | None = None,
    db: Session | None = None,
) -> None:
    suggestion.status, suggestion.outcome = status, outcome
    suggestion.decided_by, suggestion.decided_at = actor.id, datetime.now(UTC)
    if negative is not None and db is not None:
        # 10.38: a wrong suggestion raises the bar for that person or pair next time.
        row = record_negative(db, suggestion, negative, actual_user_id, actor.id)
        if row is not None:
            result.negative_example = row.kind
    if outcome is not None:
        result.events.append(
            Event(
                EventType.SPEAKER_SUGGESTION_DECIDED,
                actor.id,
                conversation_id=suggestion.conversation_id,
                resource_type="speaker_suggestion",
                resource_id=str(suggestion.id),
                properties={
                    "decision": status.value,
                    "outcome": outcome.value,
                    "score": round(suggestion.score, 4),
                    "threshold": suggestion.threshold,
                },
            )
        )


def _is_enrolled_attendee(db: Session, conversation_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    return bool(
        db.scalar(
            select(func.count())
            .select_from(MeetingAttendee)
            .join(VoiceProfile, VoiceProfile.user_id == MeetingAttendee.user_id)
            .where(
                MeetingAttendee.conversation_id == conversation_id,
                MeetingAttendee.user_id == user_id,
            )
        )
    )


def rename(
    db: Session,
    queue: JobQueue,
    conversation: Conversation,
    label: str,
    actor: User,
    *,
    display_name: str | None = None,
    user_id: uuid.UUID | None = None,
    kind: SpeakerEditKind = SpeakerEditKind.RENAME,
) -> EditResult:
    """Confirm a name for a speaker: a picked Smriti user, or a typed name."""
    meeting = load_meeting(db, conversation)
    named = db.get(SpeakerName, (conversation.id, label))
    if label not in meeting.all_labels() and named is None:
        raise SpeakerEditError(f"no speaker {label!r} in this meeting")
    _check_not_me(meeting, label)
    if user_id is not None:
        person = db.get(User, user_id)
        if (
            person is None
            or not person.is_active
            or person.organization_id != meeting.conversation.organization_id
        ):
            raise SpeakerEditError("no such user")
        display_name = display_name or person.display_name or person.username
    if not display_name or not display_name.strip():
        raise SpeakerEditError("a name is needed")
    display_name = display_name.strip()
    if user_id is None:
        from smriti_backend.actions.assignment import resolve_person

        user_id, _ = resolve_person(db, display_name, meeting.conversation.organization_id)
    before = named.display_name if named else None
    if named is None:
        named = SpeakerName(
            conversation_id=conversation.id,
            speaker_label=label,
            display_name=display_name,
            user_id=user_id,
            set_by=actor.id,
        )
        db.add(named)
    else:
        named.display_name, named.user_id, named.set_by = display_name, user_id, actor.id
    suggestion = _pending(db, conversation.id, label)
    missed = (
        suggestion is None
        and user_id is not None
        and _is_enrolled_attendee(db, conversation.id, user_id)
    )
    edit = _edit(
        db,
        meeting,
        kind,
        label,
        actor,
        before=before,
        name=display_name,
        user_id=str(user_id) if user_id else None,
        suggestion_id=str(suggestion.id) if suggestion else None,
        # No suggestion, yet an enrolled attendee: the matcher missed them (10.15).
        missed_enrolled=True if missed else None,
    )
    result = EditResult(edit)
    if suggestion is not None:
        right = user_id is not None and suggestion.user_id == user_id
        _settle(
            suggestion,
            SuggestionStatus.ACCEPTED if right else SuggestionStatus.SUPERSEDED,
            SuggestionOutcome.CORRECT if right else SuggestionOutcome.WRONG,
            actor,
            result,
            negative=None if right else NegativeKind.NAMED_OTHER,
            actual_user_id=user_id,
            db=db,
        )
    if user_id is not None and db.get(VoiceProfile, user_id) is not None:
        # Learning from corrections: only for someone who enrolled (10.14).
        queue.enqueue(
            LEARN_STAGE,
            {
                "conversation_id": str(conversation.id),
                "speaker_label": label,
                "user_id": str(user_id),
                "taught_by": str(actor.id),
            },
            session=db,
        )
    elif user_id is not None:
        maybe_invite(db, user_id)
    return _finish(db, queue, meeting, result, actor)


def decide_suggestion(
    db: Session, queue: JobQueue, conversation: Conversation, label: str, accept: bool, actor: User
) -> EditResult:
    suggestion = _pending(db, conversation.id, label)
    if suggestion is None:
        raise SpeakerEditError(f"no open suggestion for {label!r}")
    if accept:
        return rename(
            db,
            queue,
            conversation,
            label,
            actor,
            user_id=suggestion.user_id,
            kind=SpeakerEditKind.ACCEPT,
        )
    meeting = load_meeting(db, conversation)
    edit = _edit(
        db, meeting, SpeakerEditKind.REJECT, label, actor, suggestion_id=str(suggestion.id)
    )
    result = EditResult(edit)
    _settle(suggestion, SuggestionStatus.REJECTED, SuggestionOutcome.WRONG, actor, result,
            negative=NegativeKind.REJECTED, db=db)  # fmt: skip
    return _finish(db, queue, meeting, result, actor, reindex=False)


def merge(
    db: Session, queue: JobQueue, conversation: Conversation, label: str, into: str, actor: User
) -> EditResult:
    """Every line of `label` becomes `into`'s (same track only)."""
    meeting = load_meeting(db, conversation)
    _check_label(meeting, label)
    _check_label(meeting, into)
    if label == into:
        raise SpeakerEditError("a speaker cannot be merged into itself")
    _check_not_me(meeting, label)
    _check_not_me(meeting, into)
    if meeting.source_of(label) != meeting.source_of(into):
        raise SpeakerEditError("speakers on different tracks cannot be merged")
    lines = meeting.lines_of(label)
    edit = _edit(db, meeting, SpeakerEditKind.MERGE, label, actor, into=into, lines=len(lines))
    _override(db, meeting, edit, lines, into)
    # The merged speaker's confirmed name carries over if `into` has none.
    named, target = (
        db.get(SpeakerName, (conversation.id, label)),
        db.get(SpeakerName, (conversation.id, into)),
    )
    if named is not None and target is None:
        db.add(
            SpeakerName(
                conversation_id=conversation.id,
                speaker_label=into,
                display_name=named.display_name,
                user_id=named.user_id,
                set_by=actor.id,
            )
        )
    states = naming_states(db, meeting.base.id)
    if states.get(label) == SpeakerEditKind.NOT_ENROLLED and target is None and into not in states:
        # Not enrolled carries over too (10.43), like a name.
        _edit(db, meeting, SpeakerEditKind.NOT_ENROLLED, into, actor, merged_from=label)
    result = EditResult(edit)
    suggestion = _pending(db, conversation.id, label)
    if suggestion is not None:
        _settle(suggestion, SuggestionStatus.SUPERSEDED, None, actor, result)
    return _finish(db, queue, meeting, result, actor)


def move_line(
    db: Session,
    queue: JobQueue,
    conversation: Conversation,
    segment_id: uuid.UUID,
    to: str | None,
    actor: User,
) -> EditResult:
    """One line to another speaker of its track; `to=None` starts a new speaker."""
    meeting = load_meeting(db, conversation)
    line = next((s for s in meeting.segments if s.id == segment_id), None)
    if line is None:
        raise SpeakerEditError("no such line in the current transcript")
    current = meeting.labels[line.id]
    if current is not None:
        _check_not_me(meeting, current)
    if to is None:
        # A number never used in this meeting (not even by a speaker merged away).
        seen = set(meeting.all_labels()) | {
            s.speaker_label for s in meeting.segments if s.speaker_label
        }
        used = {_label_order(lb)[1] for lb in seen if _label_order(lb)[0] == 1}
        to = f"Speaker {max(used, default=0) + 1}"
    else:
        _check_label(meeting, to)
        _check_not_me(meeting, to)
        if meeting.source_of(to) != line.source:
            raise SpeakerEditError("a line can only move to a speaker on its own track")
    if to == current:
        raise SpeakerEditError("the line already belongs to that speaker")
    edit = _edit(
        db,
        meeting,
        SpeakerEditKind.MOVE,
        current or "",
        actor,
        segment_id=str(line.id),
        to=to,
    )
    _override(db, meeting, edit, [line], to)
    return _finish(db, queue, meeting, EditResult(edit), actor)


def split(
    db: Session,
    queue: JobQueue,
    conversation: Conversation,
    label: str,
    segment_ids: list[uuid.UUID],
    actor: User,
) -> EditResult:
    """Split speaker (plan 10.20): the chosen lines of `label` become one new speaker
    (a number never used in the meeting). At least one line must stay with `label`.
    Recorded as one move edit listing the lines; its name, if any, stays with `label`."""
    meeting = load_meeting(db, conversation)
    _check_label(meeting, label)
    _check_not_me(meeting, label)
    own = [s for s in meeting.segments if meeting.labels[s.id] == label]
    wanted = set(segment_ids)
    chosen = [s for s in own if s.id in wanted]
    if not chosen or len(chosen) != len(wanted):
        raise SpeakerEditError("choose lines of this speaker in the current transcript")
    if len(chosen) == len(own):
        raise SpeakerEditError("leave at least one line with the speaker")
    seen = set(meeting.all_labels()) | {
        s.speaker_label for s in meeting.segments if s.speaker_label
    }
    used = {_label_order(lb)[1] for lb in seen if _label_order(lb)[0] == 1}
    to = f"Speaker {max(used, default=0) + 1}"
    edit = _edit(
        db,
        meeting,
        SpeakerEditKind.MOVE,
        label,
        actor,
        split=len(chosen),
        to=to,
        segment_ids=[str(s.id) for s in chosen],
    )
    _override(db, meeting, edit, chosen, to)
    return _finish(db, queue, meeting, EditResult(edit), actor)


def mark_unknown(
    db: Session, queue: JobQueue, conversation: Conversation, label: str, actor: User
) -> EditResult:
    """Nobody knows who this is: no name, and its suggestion counts as wrong."""
    meeting = load_meeting(db, conversation)
    _check_label(meeting, label)
    _check_not_me(meeting, label)
    named = db.get(SpeakerName, (conversation.id, label))
    before = named.display_name if named else None
    if named is not None:
        db.delete(named)
    edit = _edit(db, meeting, SpeakerEditKind.UNKNOWN, label, actor, before=before)
    result = EditResult(edit)
    suggestion = _pending(db, conversation.id, label)
    if suggestion is not None:
        _settle(suggestion, SuggestionStatus.REJECTED, SuggestionOutcome.WRONG, actor, result,
                negative=NegativeKind.UNKNOWN, db=db)  # fmt: skip
    return _finish(db, queue, meeting, result, actor)


def mark_mixed(
    db: Session, queue: JobQueue, conversation: Conversation, label: str, actor: User
) -> EditResult:
    """More than one person under this label (10.74): no name. Its suggestion says nothing
    about the suggested person's voice, so it counts neither right nor wrong."""
    meeting = load_meeting(db, conversation)
    _check_label(meeting, label)
    _check_not_me(meeting, label)
    named = db.get(SpeakerName, (conversation.id, label))
    before = named.display_name if named else None
    if named is not None:
        db.delete(named)
    edit = _edit(db, meeting, SpeakerEditKind.MIXED, label, actor, before=before)
    suggestion = _pending(db, conversation.id, label)
    if suggestion is not None:
        suggestion.status = SuggestionStatus.SUPERSEDED
    return _finish(db, queue, meeting, EditResult(edit), actor)


def mark_not_enrolled(
    db: Session,
    queue: JobQueue,
    conversation: Conversation,
    label: str,
    actor: User,
    *,
    display_name: str | None = None,
) -> EditResult:
    """A real person with no voiceprint (10.43). Optionally named, for THIS meeting
    only (10.47): the typed name is not linked to a Smriti user, no voiceprint is made
    and the voice is never recognized in another meeting. Its suggestion was wrong."""
    meeting = load_meeting(db, conversation)
    _check_label(meeting, label)
    _check_not_me(meeting, label)
    name = (display_name or "").strip() or None
    named = db.get(SpeakerName, (conversation.id, label))
    before = named.display_name if named else None
    if name is None:
        if named is not None:
            db.delete(named)
    elif named is None:
        db.add(
            SpeakerName(
                conversation_id=conversation.id,
                speaker_label=label,
                display_name=name,
                user_id=None,
                set_by=actor.id,
            )
        )
    else:
        named.display_name, named.user_id, named.set_by = name, None, actor.id
    edit = _edit(db, meeting, SpeakerEditKind.NOT_ENROLLED, label, actor, before=before, name=name)
    result = EditResult(edit)
    suggestion = _pending(db, conversation.id, label)
    if suggestion is not None:
        _settle(suggestion, SuggestionStatus.REJECTED, SuggestionOutcome.WRONG, actor, result,
                negative=NegativeKind.REJECTED, db=db)  # fmt: skip
    return _finish(db, queue, meeting, result, actor)


def _override(
    db: Session,
    meeting: Meeting,
    edit: SpeakerEdit,
    lines: list[TranscriptSegment],
    to: str,
) -> None:
    for line in lines:
        db.add(
            SegmentSpeakerOverride(
                transcript_id=edit.transcript_id,
                segment_id=line.id,
                conversation_id=meeting.conversation.id,
                before_label=meeting.labels[line.id],
                speaker_label=to,
                edit_id=edit.id,
            )
        )
        meeting.labels[line.id] = to
    db.flush()


def _finish(
    db: Session,
    queue: JobQueue,
    meeting: Meeting,
    result: EditResult,
    actor: User,
    *,
    reindex: bool = True,
) -> EditResult:
    from smriti_backend.search.reindex import request_reindex
    from smriti_backend.speaker_id.actions_follow import follow_speakers

    db.flush()
    result.assignees_changed = follow_speakers(db, meeting.conversation, actor)
    if reindex:
        request_reindex(db, queue, meeting.conversation.id)
    edit = result.edit
    record(
        db,
        actor_id=actor.id,
        action=AuditAction.EDIT,
        resource_type="speaker",
        resource_id=meeting.conversation.id,
        details={
            "edit_id": str(edit.id),
            "kind": edit.kind.value,
            "label": edit.speaker_label,
            **{k: v for k, v in edit.details.items() if k != "name"},
            "named": "name" in edit.details,
            "assignees_changed": result.assignees_changed,
            **({"negative_example": result.negative_example} if result.negative_example else {}),
        },
    )
    result.events.append(
        Event(
            EventType.SPEAKER_EDITED,
            actor.id,
            conversation_id=meeting.conversation.id,
            resource_type="speaker_edit",
            resource_id=str(edit.id),
            properties={"kind": edit.kind.value},
        )
    )
    return result


# --- invitations --------------------------------------------------------------------


def named_meetings(db: Session, user_id: uuid.UUID) -> int:
    """Distinct meetings where a confirmed speaker name is this user."""
    return int(
        db.scalar(
            select(func.count(func.distinct(SpeakerName.conversation_id))).where(
                SpeakerName.user_id == user_id
            )
        )
        or 0
    )


def maybe_invite(db: Session, user_id: uuid.UUID) -> bool:
    """Invite someone without a voiceprint to enroll once they were named in enough
    meetings. Never creates a voiceprint (only they can, by enrolling)."""
    from smriti_backend.settings import get_settings

    if db.get(VoiceProfile, user_id) is not None or db.get(EnrollInvite, user_id) is not None:
        return False
    db.flush()
    count = named_meetings(db, user_id)
    if count < get_settings().enroll_invite_after_meetings:
        return False
    db.add(EnrollInvite(user_id=user_id, meetings=count))
    db.add(
        Notification(
            user_id=user_id,
            kind=INVITE_KIND,
            conversation_id=None,
            payload=for_channel(
                {
                    "kind": INVITE_KIND,
                    "meetings": count,
                    "message": f"You were named as a speaker in {count} meetings. If you "
                    "want, you can record a short voice sample so Smriti can suggest your "
                    "name next time. It is optional, and you can delete it at any time.",
                }
            ),
        )
    )
    return True
