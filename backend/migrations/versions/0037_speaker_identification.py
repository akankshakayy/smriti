"""speaker identification (plans 10.11-10.15): meeting attendees, opt-in encrypted
voiceprints and their enrollments, speaker suggestions with outcomes, the speaker
editor's append-only edits and line overrides, enrollment invites; speaker_names
gets the user a person picked; two telemetry event types.

Every table keyed to a meeting cascades with it (CLAUDE.md, meeting deletion).

Revision ID: 0037
Revises: 0036
Create Date: 2026-11-27 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | None = "0036"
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
    "action_point_edited",
)
EVENTS_AFTER = (*EVENTS_BEFORE, "speaker_suggestion_decided", "speaker_edited")
APPEND_ONLY = ("speaker_edits", "segment_speaker_overrides")


def _events(values: tuple[str, ...]) -> None:
    op.drop_constraint("telemetry_event_type", "telemetry_events", type_="check")
    listed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint(
        "telemetry_event_type", "telemetry_events", f"event_type IN ({listed})"
    )


def _now() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _conversation() -> sa.Column:
    return sa.Column(
        "conversation_id",
        sa.Uuid(),
        sa.ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def _enum(name: str, values: tuple[str, ...]) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=16)


def upgrade() -> None:
    _events(EVENTS_AFTER)
    op.add_column(
        "speaker_names",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.create_table(
        "meeting_attendees",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _conversation(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("added_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        _now(),
    )
    op.create_index(
        "uq_meeting_attendee_user",
        "meeting_attendees",
        ["conversation_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("user_id IS NOT NULL"),
    )
    op.create_table(
        "voice_profiles",
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("embedding_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("enrolled_seconds", sa.Float(), nullable=False),
        sa.Column("consent_version", sa.String(50), nullable=False),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=False),
        _now(),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "voice_enrollments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("storage_key", sa.String(500)),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("consent_version", sa.String(50), nullable=False),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "status",
            _enum("voice_enrollment_status", ("pending", "done", "failed")),
            nullable=False,
        ),
        sa.Column("error", sa.Text()),
        sa.Column("seconds", sa.Float()),
        _now(),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "voice_profile_updates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("voice_profiles.user_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        _conversation(),
        sa.Column("speaker_label", sa.String(100), nullable=False),
        sa.Column("seconds", sa.Float(), nullable=False),
        _now(),
        sa.UniqueConstraint("user_id", "conversation_id", "speaker_label"),
    )
    op.create_table(
        "speaker_suggestions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _conversation(),
        sa.Column(
            "transcript_id",
            sa.Uuid(),
            sa.ForeignKey("transcripts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("speaker_label", sa.String(100), nullable=False),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("seconds", sa.Float(), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column(
            "status",
            _enum("speaker_suggestion_status", ("pending", "accepted", "rejected", "superseded")),
            nullable=False,
        ),
        sa.Column("outcome", _enum("speaker_suggestion_outcome", ("correct", "wrong"))),
        sa.Column("decided_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        _now(),
    )
    op.create_table(
        "speaker_edits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "transcript_id",
            sa.Uuid(),
            sa.ForeignKey("transcripts.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        _conversation(),
        sa.Column(
            "kind",
            _enum("speaker_edit_kind", ("rename", "accept", "reject", "merge", "move", "unknown")),
            nullable=False,
        ),
        sa.Column("speaker_label", sa.String(100), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("edited_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        _now(),
    )
    op.create_table(
        "segment_speaker_overrides",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "transcript_id",
            sa.Uuid(),
            sa.ForeignKey("transcripts.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "segment_id",
            sa.Uuid(),
            sa.ForeignKey("transcript_segments.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        _conversation(),
        sa.Column("before_label", sa.String(100)),
        sa.Column("speaker_label", sa.String(100), nullable=False),
        sa.Column(
            "edit_id",
            sa.Uuid(),
            sa.ForeignKey("speaker_edits.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _now(),
    )
    op.create_table(
        "enroll_invites",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("meetings", sa.Integer(), nullable=False),
        _now(),
    )
    # Edits are history: rows are added, never changed (the function exists since 0030).
    for table in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_correction_update()"
        )


def downgrade() -> None:
    for table in APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_update ON {table}")
    for table in (
        "enroll_invites",
        "segment_speaker_overrides",
        "speaker_edits",
        "speaker_suggestions",
        "voice_profile_updates",
        "voice_enrollments",
        "voice_profiles",
        "meeting_attendees",
    ):
        op.drop_table(table)
    op.drop_column("speaker_names", "user_id")
    op.execute(
        "DELETE FROM telemetry_events WHERE event_type IN "
        "('speaker_suggestion_decided', 'speaker_edited')"
    )
    _events(EVENTS_BEFORE)
