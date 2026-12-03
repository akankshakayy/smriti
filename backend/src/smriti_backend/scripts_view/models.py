"""Derived script text per transcript line, and each person's chosen view (10.29)."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class Script(StrEnum):
    ROMAN = "roman"
    ENGLISH = "english"  # machine translation


class View(StrEnum):
    ROMAN = "roman"
    ORIGINAL = "original"
    ENGLISH = "english"


class SegmentScript(OrgScoped, Base):
    __tablename__ = "segment_scripts"

    segment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE"), primary_key=True
    )
    script: Mapped[str] = mapped_column(String(16), primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str] = mapped_column(Text)
    source_sha256: Mapped[str] = mapped_column(String(64))
    converter: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TranscriptViewChoice(OrgScoped, Base):
    __tablename__ = "transcript_view_choices"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    script: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
