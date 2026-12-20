"""Run again (plan 10.62): pipeline_runs (who ran what with which model, and the
version it made; cascade with the meeting, carry its organization) and the version a
person chose as current (conversations.current_transcript_id; NULL = the newest).

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-18 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pipeline_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column(
            "requested_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            index=True,
        ),
        sa.Column("job_id", sa.Uuid()),
        sa.Column(
            "base_transcript_id", sa.Uuid(), sa.ForeignKey("transcripts.id", ondelete="SET NULL")
        ),
        sa.Column(
            "result_transcript_id",
            sa.Uuid(),
            sa.ForeignKey("transcripts.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey(
                "organizations.id", ondelete="RESTRICT", name="fk_pipeline_runs_organization_id"
            ),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.execute(
        "CREATE TRIGGER smriti_org_pipeline_runs BEFORE INSERT OR UPDATE OF organization_id, "
        "conversation_id ON pipeline_runs FOR EACH ROW EXECUTE FUNCTION "
        "smriti_fill_org('conversation_id', 'conversations', 'id')"
    )
    op.add_column(
        "conversations",
        sa.Column(
            "current_transcript_id",
            sa.Uuid(),
            sa.ForeignKey(
                "transcripts.id", ondelete="SET NULL", name="fk_conversations_current_transcript"
            ),
        ),
    )


def downgrade() -> None:
    op.drop_constraint("fk_conversations_current_transcript", "conversations")
    op.drop_column("conversations", "current_transcript_id")
    op.drop_table("pipeline_runs")
