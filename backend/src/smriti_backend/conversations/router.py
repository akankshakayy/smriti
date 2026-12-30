import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql.elements import Label

from smriti_backend.access.break_glass import audit_reads
from smriti_backend.access.dependencies import OwnedConversation, ViewableConversation
from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.access.query import access_level, restrict_to_accessible
from smriti_backend.api.deps import AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import User
from smriti_backend.conversations.clarity import confidences, unclear_lines
from smriti_backend.conversations.confidence import low_confidence_spans, words_for
from smriti_backend.conversations.corrections import corrected_texts
from smriti_backend.conversations.levels import levels_for
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.service import flagged_segments
from smriti_backend.pii.detect import PiiKind
from smriti_backend.pii.service import can_see_raw, redacted_texts
from smriti_backend.pipeline.status import PipelineState, pipeline_states, processed_at
from smriti_backend.recordings.gaps import gaps_of
from smriti_backend.scripts_view.models import Script
from smriti_backend.scripts_view.service import script_texts
from smriti_backend.speaker_id.attendees import AttendeeError, AttendeeIn, add_initial
from smriti_backend.speaker_id.labels import overridden_labels
from smriti_backend.summaries.models import Summary

router = APIRouter(tags=["conversations"])


class CreateConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    meeting_type: MeetingType
    # Who was there (plan 10.11): Smriti users or guests by name; the owner is added.
    attendees: list[AttendeeIn] = Field(default_factory=list, max_length=100)


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    owner_id: uuid.UUID
    meeting_type: MeetingType
    created_at: datetime
    recording_completed_at: datetime | None
    # When the recorder confirmed participants were told (web/desktop recorder).
    recording_consent_at: datetime | None = None
    recording_notice_version: str | None = None
    # Parts of the recording (plan 10.22): more than 1 once it was continued or audio
    # was added; while it is open, the last part is the one being recorded.
    recording_parts: int = 1
    has_transcript: bool = False
    # A diarized version exists: segments carry anonymous speaker labels.
    has_speakers: bool = False
    # The current transcript version has been summarized.
    has_summary: bool = False
    # From its jobs (GET /conversations/{id}/status has the per-stage detail):
    # awaiting_audio | running | failed | succeeded | idle.
    pipeline_state: PipelineState = PipelineState.AWAITING_AUDIO
    # When a processing stage last finished successfully ("processed 5 min ago").
    processed_at: datetime | None = None
    # The caller's own access; filled in only by GET /conversations/{id}.
    my_access: AccessLevel | None = None
    # Who transcribed the current version (faster_whisper, sarvam) and, if it was not
    # the first provider in ASR_PROVIDERS, why (plan 4.11); GET /conversations/{id} only.
    transcribed_with: str | None = None
    transcription_fallback: str | None = None
    # Stretches whose speakers were told apart in a simpler way (10.78): please check.
    simple_separation: list[dict[str, Any]] = []
    # Minutes missing from the recording (12.10): {started_at, ended_at, reason}.
    recording_gaps: list[dict[str, Any]] = []


class SegmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    transcript_id: uuid.UUID
    # The raw ASR segment this one was derived from (None for raw segments).
    source_segment_id: uuid.UUID | None
    source: TrackSource | None
    # The speaker as corrected in the speaker editor (10.14), else as diarized.
    speaker_label: str | None
    # True when people moved this line to another speaker (the diarized label stays).
    speaker_moved: bool = False
    language: str | None
    start_ms: int
    end_ms: int
    # The redacted view by default: PII replaced by markers such as "[PHONE]".
    text: str
    # PII kinds hidden in this segment (empty in the raw view).
    redacted: list[str] = []
    # Detector patterns if the line looks like an instruction to an AI (plan 6.3).
    instruction_flags: list[str] = []
    # [[start, end, confidence], ...]: character spans of words the recognizer was
    # unsure of (below ASR_LOW_CONFIDENCE_THRESHOLD), in `text` as returned (14.1).
    low_confidence: list[list[float]] = []
    # Whether word confidences exist for this line (older meetings: after backfill).
    confidence_known: bool = False
    # A person corrected this line (plan 14.3); `text` is the corrected text.
    edited: bool = False
    # Which script `text` is in (10.29): "original", "roman" or "english" (machine
    # translation). A line not converted yet stays "original".
    script: str = "original"
    # How loud the line was (dBFS) and whether it is quiet enough to check (10.21).
    level_dbfs: float | None = None
    low_audio: bool = False
    # 10.37: how sure the recognizer was of the line (None: not known), and whether
    # the line is unclear (low confidence or low audio): the app shows "[unclear]"
    # with the model's text (`text`) behind "show what the model heard".
    line_confidence: float | None = None
    unclear: bool = False
    unclear_reason: str | None = None


class ShareRequest(BaseModel):
    user_id: uuid.UUID
    level: AccessLevel = AccessLevel.VIEWER


class ShareOut(BaseModel):
    conversation_id: uuid.UUID
    user_id: uuid.UUID
    level: AccessLevel


class ShareListItem(BaseModel):
    user_id: uuid.UUID
    username: str
    display_name: str
    level: AccessLevel
    created_at: datetime


def _has_transcript() -> Label[bool]:
    """Correlated SQL: does the outer query's conversation have a transcript yet?"""
    return exists().where(Transcript.conversation_id == Conversation.id).label("has_transcript")


def _has_speakers() -> Label[bool]:
    """Correlated SQL: has the outer query's conversation been diarized?"""
    return (
        exists()
        .where(
            Transcript.conversation_id == Conversation.id,
            Transcript.kind == TranscriptKind.DIARIZED,
        )
        .label("has_speakers")
    )


def _has_summary() -> Label[bool]:
    """Correlated SQL: is the outer query's current transcript version summarized?"""
    return (
        exists()
        .where(
            Summary.conversation_id == Conversation.id,
            Summary.transcript_id.in_(current_transcript_ids()),
            Summary.replaced_at.is_(None),
        )
        .label("has_summary")
    )


def _conversation_out(
    conversation: Conversation, has_transcript: bool, has_speakers: bool, has_summary: bool
) -> ConversationOut:
    out = ConversationOut.model_validate(conversation)
    out.has_transcript = has_transcript
    out.has_speakers = has_speakers
    out.has_summary = has_summary
    return out


@router.post("/conversations", response_model=ConversationOut, status_code=201)
def create_conversation(
    body: CreateConversationRequest, user: CurrentUser, db: DbSession, request: Request
) -> ConversationOut:
    conversation = Conversation(title=body.title, owner_id=user.id, meeting_type=body.meeting_type)
    db.add(conversation)
    db.flush()
    try:
        added = add_initial(db, conversation, body.attendees, user)
    except AttendeeError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="conversation",
        resource_id=conversation.id,
        details={"meeting_type": body.meeting_type.value, "attendees": len(added)},
        request=request,
    )
    db.commit()
    return ConversationOut.model_validate(conversation)


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(user: CurrentUser, db: DbSession, request: Request) -> list[ConversationOut]:
    stmt = select(Conversation, _has_transcript(), _has_speakers(), _has_summary()).order_by(
        Conversation.created_at.desc()
    )
    rows = db.execute(restrict_to_accessible(stmt, user, Conversation.id)).all()
    states = pipeline_states(db, user, [row[0] for row in rows])
    fresh = processed_at(db, user, [row[0] for row in rows])
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="conversation",
        details={"listed": [str(row[0].id) for row in rows]},
        request=request,
    )
    audit_reads(db, user, [row[0].id for row in rows], via="conversation list", request=request)
    db.commit()
    outs = [_conversation_out(*row) for row in rows]
    for out in outs:
        out.pipeline_state = states[out.id]
        out.processed_at = fresh[out.id]
    return outs


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
def get_conversation(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> ConversationOut:
    stmt = select(Transcript.kind).where(Transcript.conversation_id == conversation.id)
    kinds = set(db.scalars(restrict_to_accessible(stmt, user, Transcript.conversation_id)))
    summarized = select(_has_summary()).where(Conversation.id == conversation.id)
    has_summary = bool(db.scalar(restrict_to_accessible(summarized, user, Conversation.id)))
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="conversation",
        resource_id=conversation.id,
        request=request,
    )
    db.commit()
    out = _conversation_out(
        conversation, bool(kinds), TranscriptKind.DIARIZED in kinds, has_summary
    )
    out.my_access = access_level(db, user, conversation)
    current = db.execute(
        restrict_to_accessible(
            select(
                Transcript.provider, Transcript.fallback_reason, Transcript.handled_windows
            ).where(
                Transcript.conversation_id == conversation.id,
                Transcript.id.in_(current_transcript_ids()),
            ),
            user,
            Transcript.conversation_id,
        )
    ).first()
    if current is not None:
        out.transcribed_with, out.transcription_fallback, handled = current
        out.simple_separation = [h for h in handled or [] if h["how"] == "simple"]
    out.recording_gaps = [g.model_dump() for g in gaps_of(db, conversation.id)]
    out.pipeline_state = pipeline_states(db, user, [conversation])[conversation.id]
    out.processed_at = processed_at(db, user, [conversation])[conversation.id]
    return out


@router.get("/conversations/{conversation_id}/segments", response_model=list[SegmentOut])
def list_segments(
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    request: Request,
    view: Literal["redacted", "raw"] = "redacted",
    script: Literal["original", "roman", "english"] = "original",
) -> list[SegmentOut]:
    """The current transcript version. PII (Aadhaar, PAN, account, card, phone) is
    redacted unless `view=raw`, which only the owner and editors may ask for (403
    otherwise, audited). `script` (10.29): the Roman view or the English machine
    translation where made (derived from the redacted text; the raw view is always
    the original); the same line ids in every script."""
    if view == "raw" and not can_see_raw(db, user, conversation.id):
        record_now(
            factory,
            actor_id=user.id,
            action=AuditAction.READ,
            resource_type="transcript",
            resource_id=conversation.id,
            outcome=AuditOutcome.DENIED,
            details={"view": "raw"},
            request=request,
        )
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="raw transcript needs editor access")
    stmt = (
        select(TranscriptSegment)
        .where(
            TranscriptSegment.conversation_id == conversation.id,
            TranscriptSegment.transcript_id.in_(current_transcript_ids()),
        )
        .order_by(TranscriptSegment.start_ms, TranscriptSegment.source)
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
        details={
            "transcript_ids": sorted({str(s.transcript_id) for s in segments}),
            "segment_count": len(segments),
            "view": view,
            "script": script,
        },
        request=request,
    )
    db.commit()
    flags = flagged_segments(db, [s.id for s in segments])
    corrected = corrected_texts(db, [s.id for s in segments])
    moved = overridden_labels(db, [s.id for s in segments])
    words = words_for(db, segments)
    for segment_id in corrected:  # the recognizer's confidence no longer applies
        words.pop(segment_id, None)
    threshold = settings.asr_low_confidence_threshold
    levels = levels_for(db, [s.id for s in segments])
    line_confidences = confidences(db, segments)
    unclear = unclear_lines(db, segments, settings)

    def confidence(out: SegmentOut) -> SegmentOut:
        out.line_confidence = line_confidences.get(out.id)
        if out.id in unclear:
            out.unclear, out.unclear_reason = True, unclear[out.id].value
        if out.id in levels:
            out.level_dbfs = levels[out.id]
            out.low_audio = levels[out.id] < settings.low_audio_dbfs
        if out.id in moved:
            out.speaker_label, out.speaker_moved = moved[out.id], True
        if out.id in words:
            out.confidence_known = True
            out.low_confidence = low_confidence_spans(out.text, words[out.id], threshold)
        return out

    if view == "raw":
        raw = [SegmentOut.model_validate(s) for s in segments]
        for out in raw:
            out.instruction_flags = flags.get(out.id, [])
            out.text, out.edited = corrected.get(out.id, out.text), out.id in corrected
            confidence(out)
        return raw
    texts = redacted_texts(db, segments)
    converted = script_texts(db, segments, Script(script), texts) if script != "original" else {}
    outs = []
    for s in segments:
        out = SegmentOut.model_validate(s)
        out.instruction_flags = flags.get(s.id, [])
        out.text = texts[s.id]
        out.edited = s.id in corrected
        out.redacted = [k.value for k in PiiKind if f"[{k.value.upper()}]" in out.text]
        out = confidence(out)
        if s.id in converted:  # word spans belong to the original text
            out.text, out.script = converted[s.id][0], script
            out.low_confidence, out.confidence_known = [], False
        outs.append(out)
    return outs


@router.get("/conversations/{conversation_id}/shares", response_model=list[ShareListItem])
def list_shares(
    conversation: OwnedConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[ShareListItem]:
    stmt = (
        select(ConversationAccess, User)
        .join(User, User.id == ConversationAccess.user_id)
        .where(ConversationAccess.conversation_id == conversation.id)
        .order_by(User.username)
    )
    rows = db.execute(
        restrict_to_accessible(stmt, user, ConversationAccess.conversation_id, AccessLevel.OWNER)
    ).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="conversation_share",
        resource_id=conversation.id,
        details={"count": len(rows)},
        request=request,
    )
    db.commit()
    return [
        ShareListItem(
            user_id=target.id,
            username=target.username,
            display_name=target.display_name,
            level=grant.level,
            created_at=grant.created_at,
        )
        for grant, target in rows
    ]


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
    if (
        target is None
        or not target.is_active
        or target.organization_id != conversation.organization_id
    ):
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
