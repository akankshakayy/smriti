"""Conversations, their transcript versions and segments.

Audio tracks live in `recordings`. A transcript is one immutable version of a
conversation's text (CLAUDE.md rule 2): the raw ASR output is stored once and
never modified; corrections will be added as new versions.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, Float, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped


class MeetingType(StrEnum):
    """Decides which audio tracks a recording needs (see recordings.models.required_sources)."""

    ONLINE = "online"  # system audio + microphone, as two tracks
    IN_ROOM = "in_room"  # microphone only


class TrackSource(StrEnum):
    MIC = "mic"  # the local microphone
    SYSTEM = "system"  # system audio: the other participants of an online meeting


class TranscriptKind(StrEnum):
    RAW_ASR = "raw_asr"  # speech recognition output, exactly as produced
    DIARIZED = "diarized"  # raw ASR text with anonymous speaker labels ("Speaker 1", ...)
    # People's corrections of lines of the version it derives from (plan 14.3): the
    # lines themselves stay as they are; `segment_corrections` holds the new text.
    CORRECTED = "corrected"


# Which version a reader sees by default: the most processed one that exists.
TRANSCRIPT_PRECEDENCE: tuple[TranscriptKind, ...] = (
    TranscriptKind.DIARIZED,
    TranscriptKind.RAW_ASR,
)


class Conversation(OrgScoped, Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(300))
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    meeting_type: Mapped[MeetingType] = mapped_column(str_enum(MeetingType, "meeting_type"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Set once all tracks are uploaded; after that the recording is closed to uploads.
    recording_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The recorder confirmed that participants were told about the recording (rule 6):
    # when, by whom, and which notice text they saw.
    recording_consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recording_consent_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    recording_notice_version: Mapped[str | None] = mapped_column(String(50))
    # How many people spoke, as the owner or an editor says (plan 10.20): a target
    # for diarization, not a cap. None: the number of attendees is the hint.
    expected_speakers: Mapped[int | None] = mapped_column()
    # How many parts the recording has (plan 10.22): 1 until the owner continues it or
    # adds audio; while the recording is open, the last part is the one being added.
    recording_parts: Mapped[int] = mapped_column(default=1, server_default="1")
    # The transcript version a person chose as current (10.62); None: the newest
    # (TRANSCRIPT_PRECEDENCE). A run again never changes it on its own.
    current_transcript_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transcripts.id", ondelete="SET NULL", use_alter=True)
    )


class Transcript(OrgScoped, Base):
    __tablename__ = "transcripts"
    __table_args__ = (
        # A conversation may have several raw ASR versions (a re-transcription adds
        # one, never edits the old); diarization runs once per raw version, plus any
        # Re-identify speakers request (10.20: `speakers_requested` set).
        Index(
            "uq_transcripts_one_diarized_per_raw",
            "derived_from_id",
            unique=True,
            postgresql_where=text("kind = 'diarized' AND speakers_requested IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[TranscriptKind] = mapped_column(str_enum(TranscriptKind, "transcript_kind"))
    # The version this one was derived from (None for raw ASR).
    derived_from_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE")
    )
    # The speech recognizer whose text this version carries: faster_whisper (local)
    # or sarvam (cloud, development only; CLAUDE.md rule 1). Diarized and corrected
    # versions inherit their base's. NULL only where it could not be backfilled.
    provider: Mapped[str | None] = mapped_column(String(40))
    # Set when the first provider in ASR_PROVIDERS did not make it (plan 4.11):
    # credits_exhausted | rate_limited | outage | not_allowed_for_cloud | not_configured.
    # Diarized and corrected versions inherit it.
    fallback_reason: Mapped[str | None] = mapped_column(String(40))
    # The model that produced it, e.g. "faster-whisper:large-v3".
    model: Mapped[str | None] = mapped_column(String(200))
    # Storage key of the full, unmodified model output (words, probabilities, ...).
    raw_output_key: Mapped[str | None] = mapped_column(String(500))
    # Re-identify speakers (10.20): the exact number of speakers asked for; None for
    # the normal diarization.
    speakers_requested: Mapped[int | None] = mapped_column()
    # Raw versions (plan 10.22): how many recording parts (0..n-1) the text covers.
    audio_parts: Mapped[int] = mapped_column(default=1, server_default="1")
    # Where the separation library stopped (10.78): [{source, start_ms, end_ms, how}],
    # how = "retried" (separated after all) or "simple" (told apart in a simpler way).
    handled_windows: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TranscriptSegment(OrgScoped, Base):
    __tablename__ = "transcript_segments"
    __table_args__ = (
        Index("ix_transcript_segments_conversation_start", "conversation_id", "start_ms"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), index=True
    )
    # The segment of the version this one derives from (None in raw ASR). A raw
    # segment can be split into several when the speaker changes mid-segment.
    source_segment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE"), index=True
    )
    # Which audio track it was heard on; mic vs. system is not a speaker identity.
    source: Mapped[TrackSource | None] = mapped_column(str_enum(TrackSource, "track_source"))
    # Anonymous diarization label ("Speaker 1"), never a guessed name (rule 3).
    speaker_label: Mapped[str | None] = mapped_column(String(100))
    # Language detected for this segment, e.g. "hi" or "en".
    language: Mapped[str | None] = mapped_column(String(16))
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    # How sure the recognizer was of this raw line (10.37): the geometric mean of its
    # tokens' probabilities (exp of the mean log-probability); None when the engine
    # gives none (Sarvam) or for older meetings. Derived lines read their raw line's.
    confidence: Mapped[float | None] = mapped_column(Float)


class SpeakerName(OrgScoped, Base):
    """A display name a person gave an anonymous speaker label ("Speaker 2" is Priya).
    Set by an editor, never guessed (rule 3); used where speakers are shown and
    searched."""

    __tablename__ = "speaker_names"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    speaker_label: Mapped[str] = mapped_column(String(100), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(200))
    # The Smriti user this name is, when a person picked them (speaker editor, 10.14);
    # None for a typed name (resolved by name where needed, only when unique).
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    set_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
