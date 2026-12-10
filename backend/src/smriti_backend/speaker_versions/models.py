"""A new speaker version of a meeting made next to the current one (plan 10.58): another
diarizer's speakers (e.g. pyannote community-1 on the R730 host) and open-set voice
matching of each against every enrolled person. It never changes the meeting's current
transcript, speakers or confirmed names: the Speakers tab shows it beside "current".

Numbers and user ids only (no text, audio or embeddings); the turns themselves are a
JSON file in Storage under the meeting. Rows go with the meeting (CASCADE)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class SpeakerVersion(OrgScoped, Base):
    __tablename__ = "speaker_versions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # e.g. "pyannote/speaker-diarization-community-1"
    model: Mapped[str] = mapped_column(String(120))
    # queued -> separating -> matching -> ready | failed
    status: Mapped[str] = mapped_column(String(20), default="queued")
    # The saved speaker count, a target only (more voices found are kept).
    target_speakers: Mapped[int | None] = mapped_column(Integer)
    job_id: Mapped[uuid.UUID | None] = mapped_column()
    turns_key: Mapped[str | None] = mapped_column(String(300))
    # [{label, seconds, clean_seconds, outcome, sureness, reason, best_user, best_score,
    #   second_user, second_score, threshold, margin, consistency, clips: [...]}]
    speakers: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    # Counts and run times (numbers only).
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
