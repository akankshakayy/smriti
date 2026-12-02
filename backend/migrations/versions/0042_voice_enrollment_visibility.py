"""Voice enrollment visibility (10.12 follow-up).

- `voice_enrollments.quality` (accepted / too_short / too_quiet / too_loud /
  too_noisy / unreadable) and `quality_metrics` (numbers only: speech seconds,
  loudness, clipping, signal-to-noise).
- `voice_enrollment_events`: what happened to a person's enrollment (enrolled,
  re-recorded, device added, needs re-recording, deleted by the person, reminded by
  an admin), with no audio and no voiceprint. It outlives the deleted voiceprint so
  admins can see "deleted by the person", and feeds the daily admin summary.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-02 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

QUALITIES = ("accepted", "too_short", "too_quiet", "too_loud", "too_noisy", "unreadable")
EVENTS = ("enrolled", "re_recorded", "device_added", "needs_re_recording", "deleted", "reminded")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.add_column("voice_enrollments", sa.Column("quality", sa.String(20)))
    op.add_column("voice_enrollments", sa.Column("quality_metrics", postgresql.JSONB()))
    op.create_check_constraint(
        "voice_enrollment_quality_valid",
        "voice_enrollments",
        f"quality IS NULL OR {_in('quality', QUALITIES)}",
    )
    op.create_table(
        "voice_enrollment_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("quality", sa.String(20)),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey(
                "organizations.id",
                ondelete="RESTRICT",
                name="fk_voice_enrollment_events_organization_id",
            ),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(_in("kind", EVENTS), name="voice_enrollment_event_kind_valid"),
    )
    op.create_index(
        "ix_voice_enrollment_events_org_created",
        "voice_enrollment_events",
        ["organization_id", "created_at"],
    )
    op.execute(
        "CREATE TRIGGER smriti_org_voice_enrollment_events BEFORE INSERT OR UPDATE OF "
        "organization_id, user_id, actor_id ON voice_enrollment_events FOR EACH ROW "
        "EXECUTE FUNCTION smriti_fill_org('user_id', 'users', 'id', 'actor_id', 'users', 'id')"
    )


def downgrade() -> None:
    op.drop_table("voice_enrollment_events")
    op.drop_constraint("voice_enrollment_quality_valid", "voice_enrollments", type_="check")
    op.drop_column("voice_enrollments", "quality_metrics")
    op.drop_column("voice_enrollments", "quality")
