"""Suggest a speaker's name only when clear (plan 10.36): `speaker_match_results`,
one row per speaker per matching run (outcome, reason, scores and seconds; user ids
only, never an embedding); cascades with the meeting.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-04 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    user = {"ondelete": "SET NULL"}
    op.create_table(
        "speaker_match_results",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "transcript_id",
            sa.Uuid(),
            sa.ForeignKey("transcripts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("speaker_label", sa.String(100), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(30)),
        sa.Column("best_user_id", sa.Uuid(), sa.ForeignKey("users.id", **user)),
        sa.Column("best_score", sa.Float()),
        sa.Column("second_user_id", sa.Uuid(), sa.ForeignKey("users.id", **user)),
        sa.Column("second_score", sa.Float()),
        sa.Column("threshold", sa.Float()),
        sa.Column("margin", sa.Float()),
        sa.Column("consistency", sa.Float()),
        sa.Column("total_seconds", sa.Float(), nullable=False),
        sa.Column("clean_seconds", sa.Float(), nullable=False),
        sa.Column("faint_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("overlap_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("unclear_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("candidates", sa.Integer(), nullable=False),
        sa.Column("scope", sa.String(20), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey(
                "organizations.id",
                ondelete="RESTRICT",
                name="fk_speaker_match_results_organization_id",
            ),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_speaker_match_results_run", "speaker_match_results", ["conversation_id", "created_at"]
    )
    op.execute(
        "CREATE TRIGGER smriti_org_speaker_match_results BEFORE INSERT OR UPDATE OF "
        "organization_id, conversation_id ON speaker_match_results FOR EACH ROW "
        "EXECUTE FUNCTION smriti_fill_org('conversation_id', 'conversations', 'id')"
    )


def downgrade() -> None:
    op.drop_table("speaker_match_results")
