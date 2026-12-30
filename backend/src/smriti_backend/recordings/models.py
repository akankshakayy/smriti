"""Audio tracks of a conversation's recording.

Each track is an original file in Storage and is never modified (CLAUDE.md
rule 2): there is at most one track per (conversation, source, part), and uploading
it again is refused. A recording continued later (plan 10.22) has further parts;
`TrackAudio` joins a source's parts into one timeline (derived).
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.conversations.models import MeetingType, TrackSource
from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped

__all__ = ["AudioTrack", "TrackAudio", "TrackSource", "required_sources"]


def required_sources(meeting_type: MeetingType) -> set[TrackSource]:
    if meeting_type == MeetingType.ONLINE:
        return {TrackSource.MIC, TrackSource.SYSTEM}
    return {TrackSource.MIC}


class AudioTrack(OrgScoped, Base):
    __tablename__ = "audio_tracks"
    __table_args__ = (
        UniqueConstraint("conversation_id", "source", "part", name="uq_audio_tracks_part"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    source: Mapped[TrackSource] = mapped_column(str_enum(TrackSource, "track_source"))
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    original_filename: Mapped[str | None] = mapped_column(String(255))
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # How it arrived (CAPTURES): the desktop recorder, the web recorder or a file upload.
    capture: Mapped[str | None] = mapped_column(String(20))
    # 0 for the first recording; 1, 2, ... for audio added later (plan 10.22).
    part: Mapped[int] = mapped_column(default=0, server_default="0")


CAPTURES = ("recorder", "web", "upload")


class RecordingGap(OrgScoped, Base):
    """A stretch of a recording in which nothing was recorded (plan 12.10): the device or
    browser slept, or the microphone was taken away. Reported by the recorder; shown on
    the meeting page, because whatever was said then is missing."""

    __tablename__ = "recording_gaps"
    __table_args__ = (
        UniqueConstraint("conversation_id", "started_at", name="uq_recording_gap"),
        CheckConstraint("reason IN ('slept', 'no_sound', 'stopped')", name="recording_gap_reason"),
        CheckConstraint("ended_at IS NULL OR ended_at >= started_at", name="recording_gap_times"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    part: Mapped[int] = mapped_column(default=0, server_default="0")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # None: recording had not started again when this was reported.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrackChunk(OrgScoped, Base):
    """One uploaded piece of a track still being recorded (resumable upload). The
    chunks are joined into the immutable track by finalize, then deleted."""

    __tablename__ = "track_chunks"
    __table_args__ = (
        UniqueConstraint("conversation_id", "source", "part", "index", name="uq_track_chunks_part"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[TrackSource] = mapped_column(str_enum(TrackSource, "track_source"))
    part: Mapped[int] = mapped_column(default=0, server_default="0")
    index: Mapped[int]
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrackAudio(OrgScoped, Base):
    """A source's parts 0..parts-1 joined into one timeline (plan 10.22): derived,
    16 kHz mono WAV, each later part starting where the longest track of the part
    before ended (a source missing from a part is silence there). The originals stay
    as they were uploaded."""

    __tablename__ = "track_audio"
    __table_args__ = (
        UniqueConstraint("conversation_id", "source", "parts", name="uq_track_audio_parts"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[TrackSource] = mapped_column(str_enum(TrackSource, "track_source"))
    parts: Mapped[int]
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    duration_ms: Mapped[int] = mapped_column(BigInteger)
    offsets_ms: Mapped[list[int]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
