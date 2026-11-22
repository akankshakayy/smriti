"""Action points across meetings (plan 10.2).

- `action_points`: the task, its origin meeting and evidence, the snapshot that
  created it, and its status (derived from the assignees and the deadline, or set
  by an explicit close).
- `action_point_assignees`: one row per person, each with their own status. An
  assignee is a person named in the cited text or a speaker whose name was
  confirmed; otherwise the row is "unconfirmed (Speaker 2)" and stays pending.
- `action_point_deadlines`: the full history; one active row at a time. The
  database refuses a *stated* deadline without evidence and a *smriti_set* one
  without a reason (rule 3).
- `action_point_dependencies`: blocked-by links (never to itself).
- `action_point_mentions`: every meeting where the action point came up.
"""

import uuid
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum


class ActionStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    OVERDUE = "overdue"
    DONE = "done"
    DROPPED = "dropped"


class AssigneeStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    DONE = "done"


class DeadlineSource(StrEnum):
    STATED = "stated"  # said in a meeting: kept as said, with the quote and evidence
    SMRITI_SET = "smriti_set"  # set by Smriti when none was stated: labelled, with a reason
    MANUAL = "manual"  # set by a person


class Acceptance(StrEnum):
    BINDING = "binding"  # stated in a meeting
    PENDING = "pending"  # set by Smriti, not yet accepted
    ACCEPTED = "accepted"  # accepted (or set) by the person
    CHANGED = "changed"  # replaced by a newer deadline


BINDING = frozenset({Acceptance.BINDING, Acceptance.ACCEPTED})


class ActionPoint(Base):
    __tablename__ = "action_points"
    __table_args__ = (
        # AI-made action points (no human creator) must cite their evidence (rule 3).
        CheckConstraint(
            "created_by IS NOT NULL OR jsonb_array_length(evidence_segment_ids) > 0",
            name="action_point_needs_evidence",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL"), index=True
    )
    origin_conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # The transcript version it was extracted from (None for manual ones).
    transcript_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transcripts.id", ondelete="SET NULL")
    )
    evidence_segment_ids: Mapped[list[str]] = mapped_column(JSONB)
    status: Mapped[ActionStatus] = mapped_column(
        str_enum(ActionStatus, "action_status"), default=ActionStatus.OPEN
    )
    # The LLM call that created it (None: created by a person).
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("llm_snapshots.id", ondelete="SET NULL")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    closed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_reason: Mapped[str | None] = mapped_column(Text)


class ActionPointAssignee(Base):
    __tablename__ = "action_point_assignees"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    action_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("action_points.id", ondelete="CASCADE"), index=True
    )
    # Who it is, as far as known: a Smriti user and/or a people-directory entry.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL")
    )
    # As shown: the name, or "unconfirmed (Speaker 2)".
    display_name: Mapped[str] = mapped_column(String(200))
    # The anonymous label the assignment rests on, if any.
    speaker_label: Mapped[str | None] = mapped_column(String(100))
    # Named in the cited text, or the speaker's name was confirmed by a person.
    confirmed: Mapped[bool] = mapped_column(default=False)
    status: Mapped[AssigneeStatus] = mapped_column(
        str_enum(AssigneeStatus, "assignee_status"), default=AssigneeStatus.PENDING
    )
    evidence_segment_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ActionPointDeadline(Base):
    __tablename__ = "action_point_deadlines"
    __table_args__ = (
        CheckConstraint(
            "source <> 'stated' OR jsonb_array_length(evidence_segment_ids) > 0",
            name="stated_deadline_needs_evidence",
        ),
        CheckConstraint(
            "source <> 'smriti_set' OR (reason IS NOT NULL AND length(btrim(reason)) > 0)",
            name="smriti_deadline_needs_reason",
        ),
        Index(
            "uq_action_point_active_deadline",
            "action_point_id",
            unique=True,
            postgresql_where=text("active"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    action_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("action_points.id", ondelete="CASCADE"), index=True
    )
    # None: stated, but not resolvable to a date ("soon"); kept as said.
    due_date: Mapped[date | None] = mapped_column(Date)
    # As said in the meeting ("by Friday"), for stated deadlines.
    stated_as: Mapped[str | None] = mapped_column(String(200))
    quote: Mapped[str | None] = mapped_column(Text)
    source: Mapped[DeadlineSource] = mapped_column(str_enum(DeadlineSource, "deadline_source"))
    reason: Mapped[str | None] = mapped_column(Text)
    evidence_segment_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    acceptance: Mapped[Acceptance] = mapped_column(str_enum(Acceptance, "deadline_acceptance"))
    active: Mapped[bool] = mapped_column(default=True)
    set_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ActionPointDependency(Base):
    """`action_point_id` is blocked by `blocked_by_id`."""

    __tablename__ = "action_point_dependencies"
    __table_args__ = (
        CheckConstraint("action_point_id <> blocked_by_id", name="no_self_dependency"),
    )

    action_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("action_points.id", ondelete="CASCADE"), primary_key=True
    )
    blocked_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("action_points.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    evidence_segment_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ActionPointMention(Base):
    __tablename__ = "action_point_mentions"
    __table_args__ = (UniqueConstraint("action_point_id", "conversation_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    action_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("action_points.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # origin | follow_up
    kind: Mapped[str] = mapped_column(String(16))
    segment_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ActionExtraction(Base):
    """One extraction per transcript version (plan 10.3): the LLM calls made and
    what was dropped and why (no citation, unsupported by the verifier, a name
    not said, a deadline not said, ...)."""

    __tablename__ = "action_extractions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), unique=True
    )
    prompt_version: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(200))
    calls: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    dropped: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    created_count: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
