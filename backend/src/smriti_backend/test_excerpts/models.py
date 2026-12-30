"""Short excerpts of real recordings for the release check (plan 10.80)."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class TestExcerpt(OrgScoped, Base):
    __test__ = False  # not a pytest class
    __tablename__ = "test_excerpts"
    __table_args__ = (
        UniqueConstraint("conversation_id", "start_ms", "end_ms", name="uq_test_excerpt"),
        CheckConstraint("kind IN ('recording', 'window')", name="test_excerpt_kind"),
        CheckConstraint("end_ms > start_ms", name="test_excerpt_times"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Deleted with its meeting: the row by this key, the file with the meeting's folder.
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # "window": sound that once stopped the separation library, exactly as it was cut.
    kind: Mapped[str] = mapped_column(String(12))
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
