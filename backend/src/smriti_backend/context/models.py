"""The global and workspace layers of the context engine (CLAUDE.md, "Context
engineering").

Global (the whole organization): the glossary and the people directory.
Workspace (a team): its members, pinned notes, and pinned items (a meeting, a
summary, or a document from the indexer, later). The session layer is not
stored: it is the meeting or question at hand (`context.assembler`).
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped


class GlossaryTerm(OrgScoped, Base):
    __tablename__ = "glossary_terms"
    __table_args__ = (UniqueConstraint("organization_id", "term"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    term: Mapped[str] = mapped_column(String(100))  # unique per organization
    # Other ways it is written or said, in any script: "AePS", "एईपीएस", ...
    aliases: Mapped[list[str]] = mapped_column(JSONB, default=list)
    expansion: Mapped[str] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Person(OrgScoped, Base):
    """Someone people mention in meetings. Not a user account, and never matched to
    an anonymous speaker label (rule 3): it only helps the LLM read names."""

    __tablename__ = "people"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    aliases: Mapped[list[str]] = mapped_column(JSONB, default=list)
    role: Mapped[str | None] = mapped_column(String(200))
    team: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class WorkspaceRole(StrEnum):
    MEMBER = "member"
    LEAD = "lead"


class Workspace(OrgScoped, Base):
    __tablename__ = "workspaces"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))  # unique per organization
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkspaceMember(OrgScoped, Base):
    __tablename__ = "workspace_members"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[WorkspaceRole] = mapped_column(str_enum(WorkspaceRole, "workspace_role"))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PinnedNote(OrgScoped, Base):
    """Team knowledge written down: conventions, current priorities, who owns what."""

    __tablename__ = "pinned_notes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PinnedItemType(StrEnum):
    CONVERSATION = "conversation"
    # A document from the mounted file share; resolved by context.documents
    # (the document indexer fills it in later).
    DOCUMENT = "document"


class PinnedItem(OrgScoped, Base):
    """Something pinned to a workspace. Pinning grants nobody access: a pinned
    meeting reaches only members who could already see it (rule 4)."""

    __tablename__ = "pinned_items"
    __table_args__ = (
        UniqueConstraint("workspace_id", "item_type", "item_id", name="uq_pinned_items_item"),
        Index("ix_pinned_items_item", "item_type", "item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    item_type: Mapped[PinnedItemType] = mapped_column(str_enum(PinnedItemType, "pinned_item_type"))
    # A conversation id, or the indexer's document id.
    item_id: Mapped[str] = mapped_column(String(200))
    pinned_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SummaryLevel(StrEnum):
    CHUNK = "chunk"
    SECTION = "section"
    MEETING = "meeting"


class ContextSummary(OrgScoped, Base):
    """One node of a long meeting's hierarchical summary (chunk -> section ->
    meeting), cached per transcript version and prompt versions. Immutable: a new
    transcript version or prompt version gets new rows. Every point lists the
    transcript segments it rests on."""

    __tablename__ = "context_summaries"
    __table_args__ = (
        UniqueConstraint(
            "transcript_id", "prompt_version", "chunk_tokens", "level", "position",
            name="uq_context_summaries_node",
        ),
    )  # fmt: skip

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE")
    )
    prompt_version: Mapped[str] = mapped_column(String(200))
    # The chunk size it was built with (CONTEXT_CHUNK_TOKENS).
    chunk_tokens: Mapped[int]
    level: Mapped[SummaryLevel] = mapped_column(str_enum(SummaryLevel, "context_summary_level"))
    position: Mapped[int]
    # [{"text": ..., "segment_ids": [...]}, ...]
    points: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    # Every segment of the transcript this node summarizes.
    covers: Mapped[list[str]] = mapped_column(JSONB)
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("llm_snapshots.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
