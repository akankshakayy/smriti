"""Questions asked of past meetings, and their cited answers.

A question is answered once, by the worker's `answer_question` job (the agent in
`qa.agent`). The stored answer is the record of what the user was told: its
claims, each with the segments it cites, the sources the prompt was built from
(the context manifest), and what the verifier dropped and why. The trace of how
it was reached (LLM calls, tool calls) is the linked agent run.

An answer contains text of the meetings it cites, so it lives only as long as
they do: `qa_question_sources` links it to each cited meeting with ON DELETE
CASCADE, and a trigger deletes the question when one of its links goes.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped


class QuestionStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    # At least one claim survived the checks and the verifier.
    ANSWERED = "answered"
    # Nothing in what the user can access supports an answer (rule 3).
    UNKNOWN = "unknown"
    FAILED = "failed"
    # A guardrail ended the run (AI switched off, a limit hit): `error` says which.
    STOPPED = "stopped"


DONE = frozenset(
    {QuestionStatus.ANSWERED, QuestionStatus.UNKNOWN, QuestionStatus.FAILED, QuestionStatus.STOPPED}
)


class Question(OrgScoped, Base):
    __tablename__ = "qa_questions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who asked: the agent acts with this user's permissions, and only they see it.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    question: Mapped[str] = mapped_column(Text)
    # Asked about one meeting (its transcript is in the context), or about all.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # The context sources the user switched off: {"exclude": [...], "workspaces": [...]}.
    switches: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[QuestionStatus] = mapped_column(str_enum(QuestionStatus, "qa_question_status"))
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL")
    )
    # [{"text", "refs": ["R1"], "segment_ids": [...], "verdict": "supported"}]
    claims: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # The context manifest: every block the answer prompt was built from.
    sources: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # The searches the agent ran: [{"query", "date_from", "date_to", "status", "hits"}]
    searches: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # Claims that were not shown, and why: [{"text", "reason"}]
    dropped: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)


class QuestionSource(OrgScoped, Base):
    """A meeting an answer cites (or was asked about)."""

    __tablename__ = "qa_question_sources"

    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("qa_questions.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), default="cited")
