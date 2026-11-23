"""inline editing (plan 14.3): corrected transcript versions with per-line
corrections, summary item corrections, and action_point_edited telemetry

Revision ID: 0030
Revises: 0029
Create Date: 2026-11-23 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EVENTS_BEFORE = (
    "transcript_edited",
    "summary_item_edited",
    "answer_copied",
    "summary_accepted",
    "question_asked",
    "approval_decided",
    "pipeline_stage_finished",
)
EVENTS_AFTER = (*EVENTS_BEFORE, "action_point_edited")

# Corrections are history: rows are added, never changed.
NO_UPDATE = """
CREATE OR REPLACE FUNCTION reject_correction_update() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% rows are append-only', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;
"""


def _events(values: tuple[str, ...]) -> None:
    op.drop_constraint("telemetry_event_type", "telemetry_events", type_="check")
    listed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint(
        "telemetry_event_type", "telemetry_events", f"event_type IN ({listed})"
    )


def _edits_table(name: str, parent: str, parent_column: str, extra: list[sa.Column]) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        *extra,
        sa.Column(
            parent_column,
            sa.Uuid(),
            sa.ForeignKey(f"{parent}.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("before_text", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("edited_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(f"ix_{name}_{parent_column}", name, [parent_column])
    op.create_index(f"ix_{name}_conversation_id", name, ["conversation_id"])
    op.execute(
        f"CREATE TRIGGER {name}_no_update BEFORE UPDATE ON {name} "
        "FOR EACH ROW EXECUTE FUNCTION reject_correction_update()"
    )


def upgrade() -> None:
    op.drop_constraint("transcript_kind", "transcripts", type_="check")
    op.create_check_constraint(
        "transcript_kind", "transcripts", "kind IN ('raw_asr', 'diarized', 'corrected')"
    )
    op.create_index(
        "uq_transcripts_one_corrected_per_base",
        "transcripts",
        ["derived_from_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'corrected'"),
    )
    op.execute(NO_UPDATE)
    _edits_table(
        "segment_corrections",
        "transcript_segments",
        "segment_id",
        [
            sa.Column(
                "transcript_id",
                sa.Uuid(),
                sa.ForeignKey("transcripts.id", ondelete="CASCADE"),
                nullable=False,
            )
        ],
    )
    op.create_index(
        "ix_segment_corrections_transcript_id", "segment_corrections", ["transcript_id"]
    )
    _edits_table("summary_item_edits", "summary_items", "item_id", [])
    _events(EVENTS_AFTER)


def downgrade() -> None:
    op.execute("DELETE FROM telemetry_events WHERE event_type = 'action_point_edited'")
    _events(EVENTS_BEFORE)
    op.drop_table("summary_item_edits")
    op.drop_table("segment_corrections")
    op.execute("DROP FUNCTION reject_correction_update()")
    op.drop_index("uq_transcripts_one_corrected_per_base", table_name="transcripts")
    op.execute("DELETE FROM transcripts WHERE kind = 'corrected'")
    op.drop_constraint("transcript_kind", "transcripts", type_="check")
    op.create_check_constraint("transcript_kind", "transcripts", "kind IN ('raw_asr', 'diarized')")
