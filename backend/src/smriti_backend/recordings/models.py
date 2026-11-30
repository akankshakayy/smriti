"""Audio tracks of a conversation's recording.

Each track is an original file in Storage and is never modified (CLAUDE.md
rule 2): there is at most one track per (conversation, source), and uploading
it again is refused.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.conversations.models import MeetingType, TrackSource
from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped

__all__ = ["AudioTrack", "TrackSource", "required_sources"]


def required_sources(meeting_type: MeetingType) -> set[TrackSource]:
    if meeting_type == MeetingType.ONLINE:
        return {TrackSource.MIC, TrackSource.SYSTEM}
    return {TrackSource.MIC}


class AudioTrack(OrgScoped, Base):
    __tablename__ = "audio_tracks"
    __table_args__ = (UniqueConstraint("conversation_id", "source"),)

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


CAPTURES = ("recorder", "web", "upload")


class TrackChunk(OrgScoped, Base):
    """One uploaded piece of a track still being recorded (resumable upload). The
    chunks are joined into the immutable track by finalize, then deleted."""

    __tablename__ = "track_chunks"
    __table_args__ = (UniqueConstraint("conversation_id", "source", "index"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[TrackSource] = mapped_column(str_enum(TrackSource, "track_source"))
    index: Mapped[int]
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
