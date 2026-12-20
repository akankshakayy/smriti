"""Which transcript version readers see.

Every version is kept (CLAUDE.md rule 2); by default a conversation is shown in its
most processed version (TRANSCRIPT_PRECEDENCE), so lines never appear twice.

A person may choose which transcription is current (plan 10.62, Run again):
`conversations.current_transcript_id` names a raw version, and the current version is
then the most processed version made from that raw one (its diarized version, else
the raw itself). NULL: the newest, as before.
"""

import uuid

from sqlalchemy import Select, case, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from smriti_backend.conversations.models import (
    TRANSCRIPT_PRECEDENCE,
    Conversation,
    Transcript,
    TranscriptKind,
)


def current_transcript_ids() -> Select[tuple]:
    """SELECT of the current version's id for every conversation that has one.

    Callers still restrict the outer query with access.query.restrict_to_accessible."""
    rank = case(
        {kind.value: i for i, kind in enumerate(TRANSCRIPT_PRECEDENCE)},
        value=Transcript.kind,
        else_=len(TRANSCRIPT_PRECEDENCE),
    )
    return (
        select(Transcript.id)
        .join(Conversation, Conversation.id == Transcript.conversation_id)
        # A corrected version overlays its base's lines (conversations.corrections);
        # readers keep reading the base lines, whose text the overlay replaces.
        .where(
            Transcript.kind.in_(TRANSCRIPT_PRECEDENCE),
            # The transcription a person chose (10.62), else any.
            or_(
                Conversation.current_transcript_id.is_(None),
                Transcript.id == Conversation.current_transcript_id,
                Transcript.derived_from_id == Conversation.current_transcript_id,
            ),
        )
        .ext(distinct_on(Transcript.conversation_id))
        .order_by(Transcript.conversation_id, rank, Transcript.created_at.desc())
    )


def current_transcript(db: Session, conversation_id: uuid.UUID) -> Transcript | None:
    """The conversation's current version (diarized or raw), or None."""
    return db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == conversation_id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()


def raw_of(db: Session, transcript: Transcript) -> Transcript:
    """The raw version a version was made from (itself for a raw one)."""
    seen = 0
    while transcript.kind != TranscriptKind.RAW_ASR and transcript.derived_from_id and seen < 5:
        base = db.get(Transcript, transcript.derived_from_id)
        if base is None:
            break
        transcript, seen = base, seen + 1
    return transcript


def current_raw_id(db: Session, conversation_id: uuid.UUID) -> uuid.UUID | None:
    """The raw version the current version was made from."""
    current = current_transcript(db, conversation_id)
    return raw_of(db, current).id if current is not None else None


def is_current(db: Session, transcript_id: uuid.UUID) -> bool:
    """Whether this version is its conversation's current version."""
    return (
        db.scalar(
            select(Transcript.id).where(
                Transcript.id == transcript_id, Transcript.id.in_(current_transcript_ids())
            )
        )
        is not None
    )
