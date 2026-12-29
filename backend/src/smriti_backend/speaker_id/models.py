"""Speaker identification (plans 10.11-10.15).

- meeting_attendees: who was in a meeting (typed at recording/upload, editable). Only
  attendees can ever be suggested as a speaker.
- voice_profiles: an OPT-IN voiceprint per user (one speaker embedding from the
  diarization model), AES-256-GCM encrypted at rest (VOICEPRINT_KEY). No API ever
  returns it; the person sees only its status and can re-record or delete it.
- voice_enrollments: a recording waiting to become a voiceprint (the audio is
  encrypted in Storage and deleted once processed).
- voice_profile_updates: which confirmed meetings refined a voiceprint, or were left
  out and why (numbers only).
- voice_profile_versions: every state a voiceprint had (10.38), so the person can go
  back to an earlier one; deleted with the voiceprint.
- speaker_negative_examples: a suggestion people said was wrong (10.38); it makes the
  bar higher for that person, or the margin wider for that pair of people.
- voice_calibrations: the weekly recalibration of the suggestion threshold per
  organization from people's confirmations (10.38), numbers only.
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
    Boolean,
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
    # Learning from meetings (10.38), encrypted like the voiceprint: the enrollment
    # recordings' voice (the anchor; None = the voiceprint itself, older rows), and the
    # weighted sum of what confirmed meetings added, its total weight and the largest
    # single meeting's weight (`speaker_id.learning.combine`).
    anchor_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    learned_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    learned_weight: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    learned_max_weight: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    # The current version (voice_profile_versions).
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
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
    """A confirmed meeting refined someone's voiceprint (learning from corrections),
    or was left out (`applied` false, `reason`). Once per meeting and speaker."""

    __tablename__ = "voice_profile_updates"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "conversation_id",
            "speaker_label",
            "model",
            name="uq_voice_profile_updates_once",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("voice_profiles.user_id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    speaker_label: Mapped[str] = mapped_column(String(100))
    # Clean speech heard (10.38: low-audio, overlapping and unclear lines left out).
    seconds: Mapped[float] = mapped_column(Float)
    applied: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    # Why it was left out (LearnSkip), or None.
    reason: Mapped[str | None] = mapped_column(String(30))
    # The voice model it was learned with (10.73): once per model.
    model: Mapped[str] = mapped_column(String(200))
    # The meeting's weight in the voiceprint (seconds, capped), its similarity to the
    # voiceprint before, and the version it made.
    weight: Mapped[float | None] = mapped_column(Float)
    score: Mapped[float | None] = mapped_column(Float)
    version: Mapped[int | None] = mapped_column(Integer)
    taught_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnSkip(StrEnum):
    """Why a confirmed meeting did not refine a voiceprint (10.38)."""

    NOT_ENOUGH_SPEECH = "not_enough_speech"  # too little clean speech
    TOO_DIFFERENT = "too_different"  # far from the voiceprint: probably a wrong name
    OTHER_MODEL = "other_model"
    HELD_OUT_WORSE = "held_out_worse"  # wrong names rose on speech kept aside (10.73)


class VoiceChange(StrEnum):
    ENROLLED = "enrolled"
    RE_RECORDED = "re_recorded"
    DEVICE_ADDED = "device_added"
    LEARNED = "learned"
    ROLLED_BACK = "rolled_back"
    # Made afresh for another voice model from confirmed meetings, no recording (10.73).
    REBUILT = "rebuilt"


class VoiceProfileVersion(OrgScoped, Base):
    """One state of a voiceprint (10.38): everything needed to go back to it. Never
    returned by any API (only the version number, kind of change and date)."""

    __tablename__ = "voice_profile_versions"
    __table_args__ = (UniqueConstraint("user_id", "version"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("voice_profiles.user_id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    change: Mapped[str] = mapped_column(String(20))
    embedding_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    anchor_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    learned_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    learned_weight: Mapped[float] = mapped_column(Float, default=0.0)
    learned_max_weight: Mapped[float] = mapped_column(Float, default=0.0)
    model: Mapped[str] = mapped_column(String(200))
    dimension: Mapped[int] = mapped_column(Integer)
    samples: Mapped[int] = mapped_column(Integer)
    recordings: Mapped[int] = mapped_column(Integer)
    enrolled_seconds: Mapped[float] = mapped_column(Float)
    # A rollback: the version it went back to.
    restored_version: Mapped[int | None] = mapped_column(Integer)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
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
    # A real person who has no voiceprint (10.43; optionally named for this meeting
    # only, 10.47). Never matched again, never given a voiceprint.
    NOT_ENROLLED = "not_enrolled"
    # More than one person under this label (10.74): never named, matched or learned from
    # until the meeting is separated again.
    MIXED = "mixed"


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


class NegativeKind(StrEnum):
    REJECTED = "rejected"  # "not this person", nobody named
    NAMED_OTHER = "named_other"  # people named someone else
    UNKNOWN = "unknown"  # marked unknown


class SpeakerNegativeExample(OrgScoped, Base):
    """A suggestion people said was wrong (10.38). With the person it really was
    (`actual_user_id`) the margin for that pair is widened; without, the suggested
    person's threshold is raised (`speaker_id.negatives`). Scores and user ids only."""

    __tablename__ = "speaker_negative_examples"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    suggestion_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("speaker_suggestions.id", ondelete="CASCADE"), unique=True
    )
    speaker_label: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))
    suggested_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    score: Mapped[float] = mapped_column(Float)
    actual_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    # The actual person's score in the same run, when they were the runner-up.
    actual_score: Mapped[float | None] = mapped_column(Float)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VoiceCalibration(OrgScoped, Base):
    """One weekly recalibration of an organization's suggestion threshold (10.38):
    from every settled speaker, the lowest threshold whose suggestions would have been
    right at least VOICE_TARGET_PRECISION of the time, and the coverage that gives.
    Numbers only. The newest applied row is the organization's threshold."""

    __tablename__ = "voice_calibrations"
    __table_args__ = (Index("ix_voice_calibrations_org_created", "organization_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    week: Mapped[str] = mapped_column(String(10))  # ISO week, e.g. 2026-W50
    # Scores of different voice models are not on one scale (10.73).
    model: Mapped[str] = mapped_column(String(200))
    examples: Mapped[int] = mapped_column(Integer)
    correct: Mapped[int] = mapped_column(Integer)
    threshold_before: Mapped[float] = mapped_column(Float)
    threshold: Mapped[float] = mapped_column(Float)
    margin: Mapped[float] = mapped_column(Float)
    target_precision: Mapped[float] = mapped_column(Float)
    # At the new threshold (None: nothing would be suggested / nobody to cover).
    precision: Mapped[float | None] = mapped_column(Float)
    coverage: Mapped[float | None] = mapped_column(Float)
    # The same at the threshold before, for comparison.
    precision_before: Mapped[float | None] = mapped_column(Float)
    coverage_before: Mapped[float | None] = mapped_column(Float)
    applied: Mapped[bool] = mapped_column(Boolean)
    # Why not applied, or how: not_enough_examples / target_not_reached / ok.
    note: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
