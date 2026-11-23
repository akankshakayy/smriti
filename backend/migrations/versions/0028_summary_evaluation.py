"""summaries: the evaluator's verdict per item and the pass rate per summary

Revision ID: 0028
Revises: 0027
Create Date: 2026-11-23 05:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("summaries", sa.Column("pass_rate", sa.Float(), nullable=True))
    op.add_column("summaries", sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("summaries", sa.Column("evaluator_prompt", sa.String(length=50), nullable=True))
    op.add_column("summary_items", sa.Column("verdict", sa.String(length=16), nullable=True))
    op.add_column("summary_items", sa.Column("verdict_reason", sa.Text(), nullable=True))
    op.add_column("summary_items", sa.Column("evaluator_snapshot_id", sa.Uuid(), nullable=True))
    op.create_check_constraint(
        "summary_item_verdict",
        "summary_items",
        "verdict IS NULL OR verdict IN ('supported', 'partial', 'unsupported')",
    )
    op.create_foreign_key(
        "fk_summary_items_evaluator_snapshot", "summary_items", "llm_snapshots",
        ["evaluator_snapshot_id"], ["id"], ondelete="SET NULL",
    )  # fmt: skip


def downgrade() -> None:
    op.drop_constraint("fk_summary_items_evaluator_snapshot", "summary_items", type_="foreignkey")
    op.drop_constraint("summary_item_verdict", "summary_items", type_="check")
    for column in ("evaluator_snapshot_id", "verdict_reason", "verdict"):
        op.drop_column("summary_items", column)
    for column in ("evaluator_prompt", "evaluated_at", "pass_rate"):
        op.drop_column("summaries", column)
