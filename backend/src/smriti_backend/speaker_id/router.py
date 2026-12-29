"""Attendees and the speaker editor API (plans 10.11, 10.13, 10.14).

Reading needs view access; every change needs edit access (owner or editor) on the
meeting (rule 4 via the access dependencies). Every read and change is audited
(rule 5); speaker changes go through `speaker_id.service`."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.api.deps import AppJobQueue, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.models import Conversation
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id import service
from smriti_backend.speaker_id.attendees import AttendeeError, AttendeeIn, add_attendee, rematch
from smriti_backend.speaker_id.confirm import ClipOut, speaker_clips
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
    out = editor_view(db, conversation, user)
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


def _apply(
    db: DbSession,
    telemetry: Telemetry,
    conversation: object,
    run: object,
    user: object = None,
) -> EditorOut:
    try:
        result = run()  # type: ignore[operator]
    except service.SpeakerEditError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    for event in result.events:
        telemetry.emit(event)  # after the commit, never blocking the request
    return editor_view(db, conversation, user)  # type: ignore[arg-type]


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
        user=user,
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
        user=user,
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
        user=user,
    )


class InviteSuggestionOut(BaseModel):
    meetings: int
    notified: int
    already: bool


@router.post(
    "/conversations/{conversation_id}/speakers/{speaker_label}/invite-suggestion",
    response_model=InviteSuggestionOut,
)
def suggest_enroll_invite(
    speaker_label: str, conversation: EditableConversation, user: CurrentUser, db: DbSession
) -> InviteSuggestionOut:
    """10.47: a typed name that keeps coming back without a voiceprint: tell the
    organization's admins (once per name)."""
    from smriti_backend.settings import get_settings
    from smriti_backend.speaker_id.typed_names import InviteError, suggest_invite

    try:
        out = suggest_invite(
            db, user, conversation, speaker_label, get_settings().enroll_invite_after_meetings
        )
    except InviteError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    return InviteSuggestionOut(**out)  # type: ignore[arg-type]


class NotEnrolledIn(BaseModel):
    # Optional: a name for this meeting only (10.47), never linked to a voice.
    display_name: str | None = Field(default=None, max_length=200)


@router.post(
    "/conversations/{conversation_id}/speakers/{speaker_label}/not-enrolled",
    response_model=EditorOut,
)
def speaker_not_enrolled(
    speaker_label: str,
    body: NotEnrolledIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> EditorOut:
    """A real person with no voiceprint (10.43): the answer key's "not enrolled"."""
    return _apply(
        db,
        telemetry,
        conversation,
        lambda: service.mark_not_enrolled(
            db, queue, conversation, speaker_label, user, display_name=body.display_name
        ),
        user=user,
    )


@router.get(
    "/conversations/{conversation_id}/speaker-clips", response_model=dict[str, list[ClipOut]]
)
def clips_to_confirm(
    conversation: EditableConversation, user: CurrentUser, db: DbSession, request: Request
) -> dict[str, list[ClipOut]]:
    """Confirm speakers (10.74): where to listen for each speaker (times only; the sound
    itself comes from the audited clip endpoint)."""
    try:
        out = speaker_clips(db, conversation, get_settings())
    except service.SpeakerEditError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="speaker_clips",
        resource_id=conversation.id,
        details={"speakers": len(out)},
        request=request,
    )
    db.commit()
    return out


@router.post(
    "/conversations/{conversation_id}/speakers/{speaker_label}/mixed", response_model=EditorOut
)
def speaker_mixed(
    speaker_label: str,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> EditorOut:
    """Two people (or more) under one label (10.74)."""
    return _apply(
        db,
        telemetry,
        conversation,
        lambda: service.mark_mixed(db, queue, conversation, speaker_label, user),
        user=user,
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
        user=user,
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
        user=user,
    )


class SplitIn(BaseModel):
    # The lines (of this speaker) that become a new speaker.
    segment_ids: list[uuid.UUID] = Field(min_length=1, max_length=5000)


@router.post(
    "/conversations/{conversation_id}/speakers/{speaker_label}/split", response_model=EditorOut
)
def split_speaker(
    speaker_label: str,
    body: SplitIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
) -> EditorOut:
    """Split speaker (10.20): the chosen lines become one new speaker."""
    return _apply(
        db,
        telemetry,
        conversation,
        lambda: service.split(db, queue, conversation, speaker_label, body.segment_ids, user),
        user=user,
    )


class ExpectedIn(BaseModel):
    # How many people spoke; null: use the number of attendees.
    expected_speakers: int | None = Field(default=None, ge=1, le=30)


@router.put("/conversations/{conversation_id}/expected-speakers", response_model=EditorOut)
def set_expected_speakers(
    body: ExpectedIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> EditorOut:
    """The meeting's number of speakers (10.20): a target for diarization (new
    transcriptions and Re-identify), never a cap. Owners and editors; audited."""
    before = conversation.expected_speakers
    conversation.expected_speakers = body.expected_speakers
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="expected_speakers",
        resource_id=conversation.id,
        details={"from": before, "to": body.expected_speakers},
        request=request,
    )
    db.commit()
    return editor_view(db, conversation, user)


class ReidentifyIn(BaseModel):
    num_speakers: int = Field(ge=1, le=30)


class ReidentifyOut(BaseModel):
    conversation_id: uuid.UUID
    job_id: uuid.UUID
    num_speakers: int


@router.post("/conversations/{conversation_id}/speakers/reidentify", response_model=ReidentifyOut)
def reidentify_speakers(
    body: ReidentifyIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> ReidentifyOut:
    """Re-identify speakers (10.20): diarize the finished meeting again with
    `num_speakers` as the target, never a cap (10.42: more voices found are kept; fewer
    are clustered again into it), with no re-transcription, as a new version; then
    voice matching runs again. Names confirmed for the old speakers are cleared (they
    would point at other voices now). Owners and editors; 409 while speaker labelling
    or transcription runs."""
    from datetime import UTC, datetime

    from smriti_backend.conversations.models import Transcript, TranscriptKind
    from smriti_backend.jobs import Job, JobStatus

    db.execute(select(Conversation.id).where(Conversation.id == conversation.id).with_for_update())
    busy = db.scalar(
        select(Job.id).where(
            Job.conversation_id == conversation.id,
            Job.stage.in_(["transcribe", "transcribe_indic", "ingest_transcription", "diarize"]),
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
    )
    if busy is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="transcription or speaker labelling is running"
        )
    has_raw = db.scalar(
        select(Transcript.id).where(
            Transcript.conversation_id == conversation.id,
            Transcript.kind == TranscriptKind.RAW_ASR,
        )
    )
    if has_raw is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="the meeting has no transcript yet")
    job_id = queue.enqueue(
        "diarize",
        {
            "conversation_id": str(conversation.id),
            "reidentify": {
                "num_speakers": body.num_speakers,
                "requested_at": datetime.now(UTC).isoformat(),
                "actor_id": str(user.id),
            },
        },
        session=db,
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="speakers",
        resource_id=conversation.id,
        details={
            "event": "reidentify_requested",
            "num_speakers": body.num_speakers,
            "job_id": str(job_id),
        },
        request=request,
    )
    db.commit()
    return ReidentifyOut(
        conversation_id=conversation.id, job_id=job_id, num_speakers=body.num_speakers
    )
