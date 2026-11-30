"""voice enrollment by free speech (10.12): an enrollment is either a new voiceprint
(replace) or a second recording on another device added to it (add); a voiceprint
counts its enrollment recordings.

Revision ID: 0039
Revises: 0038
Create Date: 2026-11-30 13:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "voice_enrollments",
        sa.Column("kind", sa.String(10), nullable=False, server_default="replace"),
    )
    op.create_check_constraint(
        "voice_enrollment_kind_valid", "voice_enrollments", "kind IN ('replace', 'add')"
    )
    op.add_column(
        "voice_profiles",
        sa.Column("recordings", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("voice_profiles", "recordings")
    op.drop_constraint("voice_enrollment_kind_valid", "voice_enrollments", type_="check")
    op.drop_column("voice_enrollments", "kind")
