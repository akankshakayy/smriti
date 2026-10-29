"""Conversations and their transcript segments.

Audio tracks live in `recordings`. The transcription pipeline will extend these
further (raw vs. corrected versions, speakers).
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum


class MeetingType(StrEnum):
    """Decides which audio tracks a recording needs (see recordings.models.required_sources)."""

    ONLINE = "online"  # system audio + microphone, as two tracks
    IN_ROOM = "in_room"  # microphone only


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(300))
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    meeting_type: Mapped[MeetingType] = mapped_column(str_enum(MeetingType, "meeting_type"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Set once all tracks are uploaded; after that the recording is closed to uploads.
    recording_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"
    __table_args__ = (
        Index("ix_transcript_segments_conversation_start", "conversation_id", "start_ms"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    speaker_label: Mapped[str | None] = mapped_column(String(100))
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
