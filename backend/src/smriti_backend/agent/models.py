"""Agent traces, the per-tool kill switch, and approvals.

- agent_runs / agent_steps: what an agent did, step by step. An `llm` step is one
  gateway call; a `tool` step is one tool call, linked to the snapshot of the LLM
  call that chose it. Steps are appended, never edited (a tool run after approval
  is a new step).
- tool_settings: the enabled flag per tool, read on every call, so switching a
  tool off takes effect at once everywhere.
- tool_approvals: a write or external tool call waiting for a person.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped, OrgScopedOptional


class RunStatus(StrEnum):
    RUNNING = "running"
    # Waiting for a person to decide on a tool call.
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    # Ended by a guardrail before finishing: `stop_reason` says which.
    STOPPED = "stopped"


class StopReason(StrEnum):
    AI_DISABLED = "ai_disabled"
    MAX_STEPS = "max_steps"
    MAX_SECONDS = "max_seconds"
    MAX_TOKENS = "max_tokens"
    RATE_LIMITED = "rate_limited"


class StepKind(StrEnum):
    LLM = "llm"
    TOOL = "tool"


class StepStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    # The tool is switched off, unknown, or the arguments are invalid.
    REFUSED = "refused"
    AWAITING_APPROVAL = "awaiting_approval"
    REJECTED = "rejected"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class AgentRun(OrgScopedOptional, Base):
    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Whose permissions every tool call uses.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # The conversation it works on, if one; the trace is deleted with it.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(100))
    # What it was asked to do, e.g. the user's question.
    goal: Mapped[str | None] = mapped_column(Text)
    status: Mapped[RunStatus] = mapped_column(str_enum(RunStatus, "agent_run_status"))
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(Text)


class AgentStep(OrgScoped, Base):
    __tablename__ = "agent_steps"
    __table_args__ = (Index("ix_agent_steps_run_position", "run_id", "position", unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    position: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    kind: Mapped[StepKind] = mapped_column(str_enum(StepKind, "agent_step_kind"))
    # llm: this call's snapshot; tool: the snapshot of the LLM call that chose the tool.
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("llm_snapshots.id", ondelete="SET NULL"), index=True
    )
    tool_name: Mapped[str | None] = mapped_column(String(100))
    arguments: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Bytes of the JSON result (the result itself is not kept in the trace).
    result_size: Mapped[int | None]
    duration_ms: Mapped[int]
    status: Mapped[StepStatus] = mapped_column(str_enum(StepStatus, "agent_step_status", length=32))
    error: Mapped[str | None] = mapped_column(Text)
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tool_approvals.id", ondelete="SET NULL")
    )


class ToolSetting(Base):
    """The kill switch of one tool; no row means its registered default."""

    __tablename__ = "tool_settings"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    enabled: Mapped[bool]
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class ToolApproval(OrgScoped, Base):
    __tablename__ = "tool_approvals"
    __table_args__ = (Index("ix_tool_approvals_status_user", "status", "requested_for"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    tool_name: Mapped[str] = mapped_column(String(100))
    risk: Mapped[str] = mapped_column(String(16))
    # As the agent proposed them, and as approved (edit-then-approve changes them).
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    approved_arguments: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # The user the agent acts for: the tool runs with their permissions.
    requested_for: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    status: Mapped[ApprovalStatus] = mapped_column(str_enum(ApprovalStatus, "tool_approval_status"))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The tool's result once approved and run, or its error.
    result: Mapped[Any | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
