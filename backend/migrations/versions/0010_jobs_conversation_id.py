"""jobs know their conversation

A conversation_id column (from payload->>'conversation_id') so a conversation's
pipeline status can be read through the access-control helper.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-03 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID_PATTERN = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


def upgrade() -> None:
    op.add_column("jobs", sa.Column("conversation_id", sa.Uuid(), nullable=True))
    # Existing jobs: take it from the payload, if it names a conversation that exists.
    op.execute(
        sa.text(
            "UPDATE jobs SET conversation_id = (payload->>'conversation_id')::uuid "
            "WHERE payload->>'conversation_id' ~ :pattern "
            "AND EXISTS (SELECT 1 FROM conversations c "
            "WHERE c.id = (jobs.payload->>'conversation_id')::uuid)"
        ).bindparams(pattern=UUID_PATTERN)
    )
    op.create_foreign_key(
        "jobs_conversation_id_fkey",
        "jobs",
        "conversations",
        ["conversation_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(op.f("ix_jobs_conversation_id"), "jobs", ["conversation_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_jobs_conversation_id"), table_name="jobs")
    op.drop_constraint("jobs_conversation_id_fkey", "jobs", type_="foreignkey")
    op.drop_column("jobs", "conversation_id")
