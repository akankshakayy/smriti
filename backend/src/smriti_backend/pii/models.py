import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class PiiSpan(OrgScoped, Base):
    """One PII match in a transcript segment: [start, end) of its text. The
    redacted view replaces these; the segment itself is never changed."""

    __tablename__ = "pii_spans"
    __table_args__ = (Index("ix_pii_spans_segment", "segment_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), index=True
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE")
    )
    start: Mapped[int]
    end: Mapped[int]
    # aadhaar | pan | account | card | phone
    kind: Mapped[str] = mapped_column(String(16))
    detector_version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PiiScreening(OrgScoped, Base):
    """A transcript version was screened (its spans are complete) by this detector
    version. Versions without one are redacted by detecting on the fly."""

    __tablename__ = "pii_screenings"

    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    detector_version: Mapped[int]
    span_count: Mapped[int]
    screened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
