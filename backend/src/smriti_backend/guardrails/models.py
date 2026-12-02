import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class InstructionFlag(OrgScoped, Base):
    """A transcript segment that looks like an instruction to an AI (plan 6.3).
    A flag never changes or hides the text; it makes the attempt visible."""

    __tablename__ = "instruction_flags"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), index=True
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE"), index=True
    )
    # The detector patterns it matched, e.g. ["ignore_instructions", "mark_all_done"].
    patterns: Mapped[list[str]] = mapped_column(JSONB)
    detector_version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    kind: Mapped[str] = mapped_column(String(32), default="instruction_like")
