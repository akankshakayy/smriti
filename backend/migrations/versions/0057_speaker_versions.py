"""Speaker versions made next to the current one (plan 10.58): another diarizer's
speakers and open-set voice matching, numbers and user ids only; cascade with the
meeting and carry its organization.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-10 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "speaker_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("target_speakers", sa.Integer()),
        sa.Column("job_id", sa.Uuid()),
        sa.Column("turns_key", sa.String(300)),
        sa.Column("speakers", JSONB(), nullable=False, server_default="[]"),
        sa.Column("summary", JSONB(), nullable=False, server_default="{}"),
        sa.Column("error", sa.String(200)),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey(
                "organizations.id", ondelete="RESTRICT", name="fk_speaker_versions_organization_id"
            ),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.execute(
        "CREATE TRIGGER smriti_org_speaker_versions BEFORE INSERT OR UPDATE OF organization_id, "
        "conversation_id ON speaker_versions FOR EACH ROW EXECUTE FUNCTION "
        "smriti_fill_org('conversation_id', 'conversations', 'id')"
    )


def downgrade() -> None:
    op.drop_table("speaker_versions")
