"""Context snapshots: one immutable row per LLM call, made by the gateway.

A snapshot holds everything needed to explain or replay a call: the exact
messages sent, the template and version they were rendered from, the model and
endpoint, the context items the prompt was built from (with ids and scores),
token counts, latency, and the reply or the error. The migration installs a
trigger that rejects UPDATE; rows are deleted only together with their
conversation, since they contain its text.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScopedOptional


class SnapshotStatus(StrEnum):
    OK = "ok"
    ERROR = "error"


class LLMSnapshot(OrgScopedOptional, Base):
    __tablename__ = "llm_snapshots"
    __table_args__ = (Index("ix_llm_snapshots_template", "template_name", "template_version"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # What the call was for, e.g. "summarize.extract".
    purpose: Mapped[str] = mapped_column(String(100))
    # The conversation whose content went into the prompt, if any.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    template_name: Mapped[str] = mapped_column(String(100))
    template_version: Mapped[int]
    # Who answered: ollama / vllm (on premises), claude_cli (cloud, development
    # only; CLAUDE.md rule 1). "openai_compatible" for calls before it was recorded.
    provider: Mapped[str] = mapped_column(String(40), index=True)
    model: Mapped[str] = mapped_column(String(200))
    endpoint: Mapped[str] = mapped_column(String(500))
    # Sampling parameters (temperature, response format, ...).
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # The exact assembled prompt: [{"role": ..., "content": ...}, ...].
    messages: Mapped[list[dict[str, str]]] = mapped_column(JSONB)
    # What the prompt was built from: [{"source", "id", "ref", "score"}, ...].
    context: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    prompt_tokens: Mapped[int | None]
    completion_tokens: Mapped[int | None]
    latency_ms: Mapped[int]
    status: Mapped[SnapshotStatus] = mapped_column(str_enum(SnapshotStatus, "snapshot_status"))
    output: Mapped[str | None] = mapped_column(Text)
    finish_reason: Mapped[str | None] = mapped_column(String(50))
    error: Mapped[str | None] = mapped_column(Text)
    # What the provider says the call cost (Claude CLI's total_cost_usd); NULL for
    # on-prem calls, whose cost is compute time (metrics.cost).
    cost_usd: Mapped[float | None]
