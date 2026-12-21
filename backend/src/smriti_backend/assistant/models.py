"""A message to the Smriti Assistant and its answer (plan 11.7). Only the person who
wrote it sees it; no meeting content is stored here (help answers come from the app
guide)."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped


class MessageStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    UNKNOWN = "unknown"  # the guide does not answer it (nothing survived)
    STOPPED = "stopped"  # a limit, the rate or the AI switch stopped the run
    FAILED = "failed"


class AssistantMessage(OrgScoped, Base):
    __tablename__ = "assistant_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # One chat (the panel's conversation); earlier turns of it are context.
    thread_id: Mapped[uuid.UUID] = mapped_column(index=True)
    text: Mapped[str] = mapped_column(Text)
    # The app page the person was on (a path such as /actions), never a full URL.
    page: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[MessageStatus] = mapped_column(
        str_enum(MessageStatus, "assistant_message_status")
    )
    # [{"text", "sections": [{"id", "title", "link"}], "verdict"}]
    answer: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    follow_up: Mapped[str | None] = mapped_column(Text)
    dropped: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # The guide sections it was shown.
    shown: Mapped[list[str] | None] = mapped_column(JSONB)
    # 11.8: help / act / ask / refuse; a short line for the person (ask, refuse, act);
    # [{"tool", "risk", "status", "approval_id", "error", "result"}]: what it did or
    # proposed. Results hold ids only: titles and names are looked up when read.
    mode: Mapped[str | None] = mapped_column(String(10))
    say: Mapped[str | None] = mapped_column(Text)
    actions: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL")
    )
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
