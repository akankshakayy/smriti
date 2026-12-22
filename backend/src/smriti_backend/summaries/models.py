"""Summaries of a transcript version and their cited items.

A summary is generated once per transcript version and never edited: its full
LLM exchange is kept in Storage (`raw_output_key`), and its items are stored
here. Every item cites at least one segment of the version it summarizes; an
owner or due date is kept only when the cited text supports it, else it is
NULL and shown as "unknown" (rule 3).
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped


class SummaryItemKind(StrEnum):
    POINT = "point"  # a point of the overall summary
    DECISION = "decision"  # something the meeting agreed on
    COMMITMENT = "commitment"  # someone promised to do something
    ACTION_ITEM = "action_item"  # a task that needs doing, owner or not


class Summary(OrgScoped, Base):
    __tablename__ = "summaries"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # The transcript version summarized; one current summary per version (10.67:
    # "Summarize again" adds a newer one and marks this one replaced; partial unique
    # index `uq_summaries_current`).
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), index=True
    )
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The LLM that wrote it, as configured (LLM_MODEL).
    model: Mapped[str] = mapped_column(String(200))
    # Which prompt produced it (smriti_worker.summarize.PROMPT_VERSION).
    prompt_version: Mapped[str] = mapped_column(String(50))
    # Storage key of the full LLM exchange: prompts, raw replies, dropped items.
    raw_output_key: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # The evaluator (plan 9.2): share of items supported by their cited lines.
    pass_rate: Mapped[float | None]
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evaluator_prompt: Mapped[str | None] = mapped_column(String(50))


class SummaryItem(OrgScoped, Base):
    __tablename__ = "summary_items"
    __table_args__ = (Index("ix_summary_items_summary_position", "summary_id", "position"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    summary_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("summaries.id", ondelete="CASCADE"))
    # Denormalized so access control can filter items by conversation directly.
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[SummaryItemKind] = mapped_column(str_enum(SummaryItemKind, "summary_item_kind"))
    # Order within the summary.
    position: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    # Who is responsible / by when, as said in the cited segments; NULL means unknown.
    owner: Mapped[str | None] = mapped_column(String(200))
    due: Mapped[str | None] = mapped_column(String(200))
    # The evaluator's verdict against the cited lines: supported | partial |
    # unsupported (hidden from employees); NULL until evaluated.
    verdict: Mapped[str | None] = mapped_column(String(16))
    verdict_reason: Mapped[str | None] = mapped_column(Text)
    evaluator_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("llm_snapshots.id", ondelete="SET NULL")
    )


class SummaryCitation(OrgScoped, Base):
    """One transcript segment an item rests on."""

    __tablename__ = "summary_citations"

    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("summary_items.id", ondelete="CASCADE"), primary_key=True
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    # Order of citations within the item.
    position: Mapped[int]


def shown_to_employees() -> object:
    """SQL condition: items the evaluator did not find unsupported (plan 9.2)."""
    from sqlalchemy import or_

    return or_(SummaryItem.verdict.is_(None), SummaryItem.verdict != "unsupported")
