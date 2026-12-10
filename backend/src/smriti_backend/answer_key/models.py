"""The answer key of a meeting (plan 10.54-10.57): who really spoke when, as people
labelled it in labelling mode or imported from a time-range file.

Each save is a new, complete version (append-only: an UPDATE is rejected by a trigger),
with who saved it and when; the newest version is the meeting's answer key. It lives
apart from the transcript versions: labelling never changes what the meeting shows.
Rows go with the meeting (CASCADE). Guests are numbered within the meeting only and
never linked to a user or a voice.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class AnswerKeyVersion(OrgScoped, Base):
    __tablename__ = "answer_key_versions"
    __table_args__ = (UniqueConstraint("conversation_id", "number"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    # editor (labelling mode) | file (an imported time-range file)
    source: Mapped[str] = mapped_column(String(20))
    # [{id, source, start_ms, end_ms, speaker: {kind, user_id, guest}, text}]
    lines: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    # Fully labelled stretches [[start_ms, end_ms], ...]: only these are scored.
    labelled: Mapped[list[list[int]]] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnswerKeyScore(OrgScoped, Base):
    """Numbers only: one scoring run of an answer key version (speaker separation and
    voice matching on its labelled stretches). Never text, names or audio."""

    __tablename__ = "answer_key_scores"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    key_number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(30))  # separation | matching | learning
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
