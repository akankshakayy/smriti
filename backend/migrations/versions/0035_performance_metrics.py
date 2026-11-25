"""performance metrics (plans 16.2, 16.3, 16.7): what the dashboard needs that was
not collected yet. Numbers only, never meeting content.

- llm_snapshots.cost_usd: the cost a provider reports per call (Claude CLI's
  total_cost_usd); NULL for on-prem calls.
- jobs.first_started_at: when a job was first claimed, so queue wait survives retries
  (started_at is the latest attempt).
- audio_tracks.capture: how the track arrived (recorder / web / upload).
- transcription_runs: one row per raw transcript version (audio length, recognition
  time, languages, billed seconds, providers tried); deleted with its meeting.
- eval_runs: `make eval` results, numbers only (no questions, no transcripts).

Revision ID: 0035
Revises: 0034
Create Date: 2026-11-25 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("llm_snapshots", sa.Column("cost_usd", sa.Float(), nullable=True))
    op.add_column("jobs", sa.Column("first_started_at", sa.DateTime(timezone=True), nullable=True))
    # Older jobs: the latest claim is the best we know.
    op.execute("UPDATE jobs SET first_started_at = started_at WHERE started_at IS NOT NULL")
    op.add_column("audio_tracks", sa.Column("capture", sa.String(20), nullable=True))
    # Older tracks: the browser recorder's chunks were joined as "recording-<source>.<ext>".
    op.execute(
        "UPDATE audio_tracks SET capture = CASE WHEN original_filename LIKE 'recording-%' "
        "THEN 'web' ELSE 'upload' END"
    )
    op.create_table(
        "transcription_runs",
        sa.Column(
            "transcript_id",
            sa.Uuid(),
            sa.ForeignKey("transcripts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model", sa.String(200), nullable=True),
        sa.Column("fallback_reason", sa.String(40), nullable=True),
        sa.Column("attempts", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("audio_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("recognition_ms", sa.BigInteger(), nullable=True),
        sa.Column("total_ms", sa.BigInteger(), nullable=True),
        sa.Column("billed_seconds", sa.Float(), nullable=True),
        sa.Column("tracks", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("suite", sa.String(40), nullable=False),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("commit", sa.String(40), nullable=True),
        sa.Column("dirty", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("provider", sa.String(80), nullable=True),
        sa.Column("model", sa.String(200), nullable=True),
        sa.Column("prompts", sa.String(300), nullable=True),
        sa.Column("coverage_note", sa.Text(), nullable=True),
        sa.Column("verified_samples", sa.Integer(), nullable=True),
        sa.Column("sample_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("totals", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("samples", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("source_file", sa.String(255), nullable=True),
        sa.Column(
            "imported_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("suite", "run_at", "provider", name="uq_eval_runs_run"),
    )
    op.create_index("ix_eval_runs_suite_run_at", "eval_runs", ["suite", "run_at"])


def downgrade() -> None:
    op.drop_index("ix_eval_runs_suite_run_at", table_name="eval_runs")
    op.drop_table("eval_runs")
    op.drop_table("transcription_runs")
    op.drop_column("audio_tracks", "capture")
    op.drop_column("jobs", "first_started_at")
    op.drop_column("llm_snapshots", "cost_usd")
