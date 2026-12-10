"""Speaker editor: "Not enrolled" (plan 10.43). A speaker can be marked as a real
person who has no voiceprint (optionally named for that meeting only, 10.47). This is
a new `speaker_edits.kind`; the state of a speaker stays its newest naming edit.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-10 10:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = ("rename", "accept", "reject", "merge", "move", "unknown")
AFTER = (*BEFORE, "not_enrolled")


def _check(values: tuple[str, ...]) -> None:
    op.drop_constraint("speaker_edit_kind", "speaker_edits", type_="check")
    listed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint("speaker_edit_kind", "speaker_edits", f"kind IN ({listed})")


def upgrade() -> None:
    _check(AFTER)


def downgrade() -> None:
    # The marks cannot be stored without the new kind: those speakers read as not named.
    op.execute("DELETE FROM speaker_edits WHERE kind = 'not_enrolled'")
    _check(BEFORE)
