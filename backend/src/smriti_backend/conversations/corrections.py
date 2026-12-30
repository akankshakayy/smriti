"""Transcript corrections (plan 14.3): people with edit rights correct lines in place.

A correction never edits a line (CLAUDE.md rule 2): the first one on a version
creates a `corrected` transcript version derived from it, and each correction is an
append-only `segment_corrections` row (the line, the text before and after, who,
when). Readers keep reading the current version's lines; `pii.service.redacted_texts`
puts the newest correction's text in their place, so the segments API, summaries,
Q&A, search chunks and sources all see corrected text while segment ids, and so every
citation, stay the same. Raw ASR and diarized rows are untouched; a newer diarized
version (re-transcription) starts clean.
"""

import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Text, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Mapped, Session, mapped_column

from smriti_backend.conversations.models import Transcript, TranscriptKind, TranscriptSegment
from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class SegmentCorrection(OrgScoped, Base):
    """One correction of one line; the newest per line is its text. Never updated."""

    __tablename__ = "segment_corrections"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # The `corrected` version this belongs to.
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), index=True
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    before_text: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    edited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def corrected_texts(db: Session, segment_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """{segment id: its newest correction} for the lines that have one."""
    ids = list(segment_ids)
    if not ids:
        return {}
    rows = db.execute(
        select(SegmentCorrection.segment_id, SegmentCorrection.text)
        .where(SegmentCorrection.segment_id.in_(ids))
        .ext(distinct_on(SegmentCorrection.segment_id))
        .order_by(SegmentCorrection.segment_id, SegmentCorrection.created_at.desc())
    ).all()
    return dict(rows)


def current_text(db: Session, segment: TranscriptSegment) -> str:
    """The line as people see it now (corrected if it was), before PII redaction."""
    return corrected_texts(db, [segment.id]).get(segment.id, segment.text)


def corrected_version(db: Session, base: Transcript) -> Transcript:
    """The `corrected` version over `base`, created on the first correction."""
    existing = db.scalars(
        select(Transcript).where(
            Transcript.kind == TranscriptKind.CORRECTED, Transcript.derived_from_id == base.id
        )
    ).first()
    if existing is not None:
        return existing
    version = Transcript(
        conversation_id=base.conversation_id,
        kind=TranscriptKind.CORRECTED,
        derived_from_id=base.id,
        provider=base.provider,  # corrections by people over that recognizer's text
        fallback_reason=base.fallback_reason,
        handled_windows=base.handled_windows,
    )
    db.add(version)
    db.flush()
    return version


def correct(
    db: Session, segment: TranscriptSegment, text: str, user_id: uuid.UUID
) -> SegmentCorrection | None:
    """Record a correction of `segment` (None if the text is unchanged). The caller
    audits and commits."""
    before = current_text(db, segment)
    if text == before:
        return None
    base = db.get(Transcript, segment.transcript_id)
    assert base is not None
    version = corrected_version(db, base)
    row = SegmentCorrection(
        transcript_id=version.id,
        segment_id=segment.id,
        conversation_id=segment.conversation_id,
        before_text=before,
        text=text,
        edited_by=user_id,
    )
    db.add(row)
    db.flush()
    return row
