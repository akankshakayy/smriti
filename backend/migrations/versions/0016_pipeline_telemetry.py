"""telemetry: pipeline_stage_finished events from the worker

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-03 22:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = (
    "transcript_edited", "summary_item_edited", "answer_copied", "summary_accepted",
    "question_asked", "approval_decided",
)  # fmt: skip
AFTER = (*BEFORE, "pipeline_stage_finished")


def _check(values: tuple[str, ...]) -> None:
    op.drop_constraint("telemetry_event_type", "telemetry_events", type_="check")
    listed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint(
        "telemetry_event_type", "telemetry_events", f"event_type IN ({listed})"
    )


def upgrade() -> None:
    _check(AFTER)


def downgrade() -> None:
    op.execute("DELETE FROM telemetry_events WHERE event_type = 'pipeline_stage_finished'")
    _check(BEFORE)
