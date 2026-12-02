"""Numbers collected for the performance dashboard. No meeting text in either table."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class TranscriptionRun(OrgScoped, Base):
    """How one raw transcript version was made: audio length, recognition time,
    languages per track, billed seconds and every provider tried (reasons only, no
    error text). Written by the transcribe stage in the version's transaction;
    `python -m smriti_worker backfill-metrics` fills older versions from their raw
    output (recognition time unknown there)."""

    __tablename__ = "transcription_runs"

    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(200))
    fallback_reason: Mapped[str | None] = mapped_column(String(40))
    # [{"provider", "outcome": used/skipped/unavailable, "reason"}]
    attempts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    # Sum of the tracks' audio length.
    audio_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    # Wall time of the provider that made it (all tracks); NULL when not measured.
    recognition_ms: Mapped[int | None] = mapped_column(BigInteger)
    # Including providers that failed before it (fallbacks).
    total_ms: Mapped[int | None] = mapped_column(BigInteger)
    billed_seconds: Mapped[float | None]
    # Peak resident memory of the recognizer's process during the run, and its CPU
    # threads (reported by the Indic worker; None for providers that do not report).
    peak_memory_mb: Mapped[float | None]
    threads: Mapped[int | None]
    # [{"source", "duration_ms", "language", "language_probability", "recognition_ms",
    #   "billed_seconds"}]
    tracks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalRun(Base):
    """One `make eval` result, numbers only (`metrics.evals.sanitize`): totals,
    per-sample scores with the sample's id and the meeting it was drafted from, the
    provider, model and prompt versions, and the golden-coverage note."""

    __tablename__ = "eval_runs"
    __table_args__ = (
        UniqueConstraint("suite", "run_at", "provider", name="uq_eval_runs_run"),
        Index("ix_eval_runs_suite_run_at", "suite", "run_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    suite: Mapped[str] = mapped_column(String(40))
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    commit: Mapped[str | None] = mapped_column(String(40))
    dirty: Mapped[bool] = mapped_column(default=False)
    provider: Mapped[str | None] = mapped_column(String(80))
    model: Mapped[str | None] = mapped_column(String(200))
    prompts: Mapped[str | None] = mapped_column(String(300))
    coverage_note: Mapped[str | None] = mapped_column(Text)
    verified_samples: Mapped[int | None]
    sample_count: Mapped[int] = mapped_column(default=0)
    totals: Mapped[dict[str, float]] = mapped_column(JSONB, default=dict)
    samples: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    source_file: Mapped[str | None] = mapped_column(String(255))
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
