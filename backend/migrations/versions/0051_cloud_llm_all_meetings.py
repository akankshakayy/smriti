"""Cloud LLM for all of an organization's meetings (plan 10.35).

- organizations: `cloud_llm_all_meetings` (NULL = the install's CLOUD_LLM_ALL_MEETINGS
  for the operator organization, off for every other one). Development only; speech-to-
  text never follows it.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-04 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("organizations", sa.Column("cloud_llm_all_meetings", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("organizations", "cloud_llm_all_meetings")
