"""Which transcript version readers see.

Every version is kept (CLAUDE.md rule 2); by default a conversation is shown in its
most processed version (TRANSCRIPT_PRECEDENCE), so lines never appear twice.
"""

from sqlalchemy import Select, case, select
from sqlalchemy.dialects.postgresql import distinct_on

from smriti_backend.conversations.models import TRANSCRIPT_PRECEDENCE, Transcript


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
        # A corrected version overlays its base's lines (conversations.corrections);
        # readers keep reading the base lines, whose text the overlay replaces.
        .where(Transcript.kind.in_(TRANSCRIPT_PRECEDENCE))
        .ext(distinct_on(Transcript.conversation_id))
        .order_by(Transcript.conversation_id, rank, Transcript.created_at.desc())
    )
