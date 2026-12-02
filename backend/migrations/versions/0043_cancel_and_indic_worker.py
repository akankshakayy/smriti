"""Cancelling a pipeline and the Indic worker (10.17).

- jobs: status `cancelled` (terminal, not a failure) and `cancelled_by`.
- service_tokens: tokens for remote workers (SHA-256 only), one organization each,
  revocable; the organization is filled by the database guard.
- transcription_runs: peak_memory_mb and threads (reported by the Indic worker).

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-02 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "'pending', 'running', 'succeeded', 'failed'"
NEW = "'pending', 'running', 'succeeded', 'failed', 'cancelled'"


def upgrade() -> None:
    op.drop_constraint("job_status", "jobs", type_="check")
    op.create_check_constraint("job_status", "jobs", f"status IN ({NEW})")
    op.add_column(
        "jobs",
        sa.Column("cancelled_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.create_table(
        "service_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("scope", sa.String(40), nullable=False),
        sa.Column("token_sha256", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey(
                "organizations.id", ondelete="RESTRICT", name="fk_service_tokens_organization_id"
            ),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.execute(
        "CREATE TRIGGER smriti_org_service_tokens BEFORE INSERT OR UPDATE OF "
        "organization_id, revoked_by ON service_tokens FOR EACH ROW "
        "EXECUTE FUNCTION smriti_fill_org('revoked_by', 'users', 'id')"
    )
    op.add_column("transcription_runs", sa.Column("peak_memory_mb", sa.Float()))
    op.add_column("transcription_runs", sa.Column("threads", sa.Integer()))


def downgrade() -> None:
    op.drop_column("transcription_runs", "threads")
    op.drop_column("transcription_runs", "peak_memory_mb")
    op.drop_table("service_tokens")
    op.execute("UPDATE jobs SET status = 'failed' WHERE status = 'cancelled'")
    op.drop_column("jobs", "cancelled_by")
    op.drop_constraint("job_status", "jobs", type_="check")
    op.create_check_constraint("job_status", "jobs", f"status IN ({OLD})")
