"""Confirm speakers (plan 10.74): "two people mixed". A speaker whose lines are more
than one person: never named, matched or learned from until separated again. A new
`speaker_edits.kind`, as 0055.

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-29 15:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0067"
down_revision: str | None = "0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = ("rename", "accept", "reject", "merge", "move", "unknown", "not_enrolled")
AFTER = (*BEFORE, "mixed")


def _check(values: tuple[str, ...]) -> None:
    op.drop_constraint("speaker_edit_kind", "speaker_edits", type_="check")
    listed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint("speaker_edit_kind", "speaker_edits", f"kind IN ({listed})")


def upgrade() -> None:
    _check(AFTER)


def downgrade() -> None:
    # The marks cannot be stored without the new kind: those speakers read as not named.
    op.execute("DELETE FROM speaker_edits WHERE kind = 'mixed'")
    _check(BEFORE)
