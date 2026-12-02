import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScopedOptional
from smriti_backend.telemetry.events import EventType


class TelemetryEvent(OrgScopedOptional, Base):
    """One thing a person did with Smriti's output. Events about a conversation
    hold its text, so they are deleted with it."""

    __tablename__ = "telemetry_events"
    __table_args__ = (Index("ix_telemetry_events_type_time", "event_type", "occurred_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_type: Mapped[EventType] = mapped_column(
        str_enum(EventType, "telemetry_event_type", length=32)
    )
    # When it happened (the request), and when the background writer stored it.
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # What it is about, e.g. ("summary_item", "<id>"), ("transcript_segment", "<id>").
    resource_type: Mapped[str | None] = mapped_column(String(50))
    resource_id: Mapped[str | None] = mapped_column(String(100))
    # Edits: the text before and after, and the character edit distance between them.
    before_text: Mapped[str | None] = mapped_column(Text)
    after_text: Mapped[str | None] = mapped_column(Text)
    edit_distance: Mapped[int | None]
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
