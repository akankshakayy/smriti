"""Speaker identification (plans 10.11-10.15).

- meeting_attendees: who was in a meeting (typed at recording/upload, editable). Only
  attendees can ever be suggested as a speaker.
- voice_profiles: an OPT-IN voiceprint per user (one speaker embedding from the
  diarization model), AES-256-GCM encrypted at rest (VOICEPRINT_KEY). No API ever
  returns it; the person sees only its status and can re-record or delete it.
- voice_enrollments: a recording waiting to become a voiceprint (the audio is
  encrypted in Storage and deleted once processed).
- voice_profile_updates: which confirmed meetings refined a voiceprint (numbers only).
- speaker_suggestions: "Speaker 2 may be Priya (0.71)" for one transcript version;
  never assigns anything; its outcome (correct / wrong) feeds the eval (10.15).
- speaker_edits / segment_speaker_overrides: the speaker editor's changes on the
  `corrected` transcript version, append-only (raw and diarized rows untouched).
- enroll_invites: one "invite to enroll" per person named in enough meetings.
- voice_enrollment_events: what happened to a person's enrollment (enrolled,
  re-recorded, device added, needs re-recording, deleted by the person, reminded),
  never audio or a voiceprint; outlives a deleted voiceprint (admin page, digest).
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped


class MeetingAttendee(OrgScoped, Base):
    __tablename__ = "meeting_attendees"
    __table_args__ = (
        Index(
            "uq_meeting_attendee_user",
            "conversation_id",
            "user_id",
            unique=True,
            postgresql_where=text("user_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # A Smriti user, or None for a guest known only by name (never suggested by voice).
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    display_name: Mapped[str] = mapped_column(String(200))
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VoiceProfile(OrgScoped, Base):
    __tablename__ = "voice_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # nonce (12 bytes) + AES-256-GCM ciphertext of the float32 embedding; the user id
    # is the associated data, so a voiceprint cannot be moved to another person.
    embedding_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    model: Mapped[str] = mapped_column(String(200))
    dimension: Mapped[int] = mapped_column(Integer)
    # How many recordings / confirmed meetings it averages (enrollment counts as one).
    samples: Mapped[int] = mapped_column(Integer, default=1)
    # Enrollment recordings in it: 1, or 2 with an optional one on another device.
    recordings: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    enrolled_seconds: Mapped[float] = mapped_column(Float)
    consent_version: Mapped[str] = mapped_column(String(50))
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class EnrollmentStatus(StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class EnrollmentKind(StrEnum):
    REPLACE = "replace"  # a new voiceprint from this recording
    ADD = "add"  # added to the existing voiceprint (another device)


class VoiceEnrollment(OrgScoped, Base):
    __tablename__ = "voice_enrollments"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Encrypted audio in Storage until processed; None afterwards.
    storage_key: Mapped[str | None] = mapped_column(String(500))
    content_type: Mapped[str] = mapped_column(String(100))
    consent_version: Mapped[str] = mapped_column(String(50))
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[EnrollmentStatus] = mapped_column(
        str_enum(EnrollmentStatus, "voice_enrollment_status"), default=EnrollmentStatus.PENDING
    )
    kind: Mapped[str] = mapped_column(
        String(10), default=EnrollmentKind.REPLACE.value, server_default="replace"
    )
    # Why it failed, in plain words (e.g. too short); never audio content.
    error: Mapped[str | None] = mapped_column(Text)
    # Detected speech in the recording (voice activity detection), not its length.
    seconds: Mapped[float | None] = mapped_column(Float)
    # The quality check's verdict (VoiceQuality) and its numbers (never audio).
    quality: Mapped[str | None] = mapped_column(String(20))
    quality_metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class VoiceQuality(StrEnum):
    ACCEPTED = "accepted"
    TOO_SHORT = "too_short"
    TOO_QUIET = "too_quiet"
    TOO_LOUD = "too_loud"  # clipping: the sound is distorted
    TOO_NOISY = "too_noisy"
    UNREADABLE = "unreadable"


class VoiceEventKind(StrEnum):
    ENROLLED = "enrolled"
    RE_RECORDED = "re_recorded"
    DEVICE_ADDED = "device_added"
    NEEDS_RE_RECORDING = "needs_re_recording"
    DELETED = "deleted"  # by the person themself
    REMINDED = "reminded"  # an admin sent a reminder to enroll


class VoiceEnrollmentEvent(OrgScoped, Base):
    __tablename__ = "voice_enrollment_events"
    __table_args__ = (
        Index("ix_voice_enrollment_events_org_created", "organization_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(30))
    quality: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VoiceProfileUpdate(OrgScoped, Base):
    """A confirmed meeting refined someone's voiceprint (learning from corrections)."""

    __tablename__ = "voice_profile_updates"
    __table_args__ = (UniqueConstraint("user_id", "conversation_id", "speaker_label"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("voice_profiles.user_id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    speaker_label: Mapped[str] = mapped_column(String(100))
    seconds: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SuggestionStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    # Replaced by a newer matching run, or the speaker was named otherwise.
    SUPERSEDED = "superseded"


class SuggestionOutcome(StrEnum):
    """For the eval (10.15): was the suggested person the one people confirmed?"""

    CORRECT = "correct"
    WRONG = "wrong"


class SpeakerSuggestion(OrgScoped, Base):
    __tablename__ = "speaker_suggestions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE")
    )
    speaker_label: Mapped[str] = mapped_column(String(100))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    score: Mapped[float] = mapped_column(Float)
    threshold: Mapped[float] = mapped_column(Float)
    seconds: Mapped[float] = mapped_column(Float)
    model: Mapped[str] = mapped_column(String(200))
    status: Mapped[SuggestionStatus] = mapped_column(
        str_enum(SuggestionStatus, "speaker_suggestion_status"), default=SuggestionStatus.PENDING
    )
    outcome: Mapped[SuggestionOutcome | None] = mapped_column(
        str_enum(SuggestionOutcome, "speaker_suggestion_outcome")
    )
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SpeakerEditKind(StrEnum):
    RENAME = "rename"
    ACCEPT = "accept"
    REJECT = "reject"
    MERGE = "merge"
    MOVE = "move"
    UNKNOWN = "unknown"


class SpeakerEdit(OrgScoped, Base):
    """One speaker-editor change, on the `corrected` version. Never updated."""

    __tablename__ = "speaker_edits"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[SpeakerEditKind] = mapped_column(str_enum(SpeakerEditKind, "speaker_edit_kind"))
    speaker_label: Mapped[str] = mapped_column(String(100))
    # rename/accept: the name (and user); merge: into which label; move: the line.
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    edited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SegmentSpeakerOverride(OrgScoped, Base):
    """A line's speaker as people corrected it (move, merge); the newest per line
    wins. The line itself keeps its diarized label (rule 2). Never updated."""

    __tablename__ = "segment_speaker_overrides"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), index=True
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    before_label: Mapped[str | None] = mapped_column(String(100))
    speaker_label: Mapped[str] = mapped_column(String(100))
    edit_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("speaker_edits.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EnrollInvite(OrgScoped, Base):
    __tablename__ = "enroll_invites"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    meetings: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SpeakerMatchResult(OrgScoped, Base):
    """What one matching run decided for one speaker (10.36): suggested, or unknown
    with the reason (`decision.Reason`), and the numbers behind it. Never a
    voiceprint or an embedding; people only as user ids. The newest run per meeting
    is the one shown (speaker editor) and counted (dashboard)."""

    __tablename__ = "speaker_match_results"
    __table_args__ = (Index("ix_speaker_match_results_run", "conversation_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE")
    )
    run_id: Mapped[uuid.UUID] = mapped_column(index=True)
    speaker_label: Mapped[str] = mapped_column(String(100))
    outcome: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(30))
    best_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    best_score: Mapped[float | None] = mapped_column(Float)
    second_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    second_score: Mapped[float | None] = mapped_column(Float)
    threshold: Mapped[float | None] = mapped_column(Float)
    margin: Mapped[float | None] = mapped_column(Float)
    consistency: Mapped[float | None] = mapped_column(Float)
    total_seconds: Mapped[float] = mapped_column(Float)
    clean_seconds: Mapped[float] = mapped_column(Float)
    faint_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    overlap_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    unclear_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    candidates: Mapped[int] = mapped_column(Integer)
    scope: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
