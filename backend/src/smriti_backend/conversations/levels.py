"""How loud each transcript line was (plan 10.21), derived from the audio.

One row per line of a meeting's current version (the raw rows are never changed);
written by the `measure_levels` stage after speaker labelling. Readers flag a line
quieter than LOW_AUDIO_DBFS as "low audio, please check". Numbers only.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class SegmentLevel(OrgScoped, Base):
    __tablename__ = "segment_levels"

    segment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # RMS of the louder 70% of 50 ms frames, dBFS.
    level_dbfs: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def levels_for(db: Session, segment_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, float]:
    if not segment_ids:
        return {}
    return dict(
        db.execute(
            select(SegmentLevel.segment_id, SegmentLevel.level_dbfs).where(
                SegmentLevel.segment_id.in_(list(segment_ids))
            )
        ).all()
    )
