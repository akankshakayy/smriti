"""running jobs hold a lease

A running job carries the token of the claim that holds it and when that lease
runs out. The worker renews it with a heartbeat; an expired lease means the
worker died, and the job is claimed again. Replaces requeue-on-startup.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-03 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("lease_token", sa.Uuid(), nullable=True))
    op.add_column("jobs", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True))
    # Jobs running now have no lease: expire it at once, so they are claimed again.
    op.execute("UPDATE jobs SET lease_expires_at = now() WHERE status = 'running'")
    op.create_index(
        "ix_jobs_running_lease",
        "jobs",
        ["lease_expires_at"],
        postgresql_where=sa.text("status = 'running'"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_running_lease", table_name="jobs")
    op.drop_column("jobs", "lease_expires_at")
    op.drop_column("jobs", "lease_token")
