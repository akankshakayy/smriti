"""Learning from every meeting (plan 10.38): versioned voiceprints with rollback
(`voice_profile_versions`, the anchor and learned parts on `voice_profiles`), the
learning log's outcome (`voice_profile_updates`: applied, reason, weight, score,
version, taught_by), negative examples (`speaker_negative_examples`, cascade with the
meeting) and the weekly recalibration (`voice_calibrations`, numbers only).

Existing voiceprints become version 1 with themselves as the anchor (a copy of the
ciphertext: the user id is the associated data, not the column).

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-07 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _org(table: str) -> sa.Column:
    return sa.Column(
        "organization_id",
        sa.Uuid(),
        sa.ForeignKey("organizations.id", ondelete="RESTRICT", name=f"fk_{table}_organization_id"),
        nullable=False,
        index=True,
    )


def _created() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _trigger(table: str, columns: str, args: str) -> None:
    op.execute(
        f"CREATE TRIGGER smriti_org_{table} BEFORE INSERT OR UPDATE OF {columns} ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION smriti_fill_org({args})"
    )


def upgrade() -> None:
    op.add_column("voice_profiles", sa.Column("anchor_encrypted", sa.LargeBinary()))
    op.add_column("voice_profiles", sa.Column("learned_encrypted", sa.LargeBinary()))
    for name in ("learned_weight", "learned_max_weight"):
        op.add_column(
            "voice_profiles", sa.Column(name, sa.Float(), nullable=False, server_default="0")
        )
    op.add_column(
        "voice_profiles", sa.Column("version", sa.Integer(), nullable=False, server_default="1")
    )
    op.execute("UPDATE voice_profiles SET anchor_encrypted = embedding_encrypted")

    updates = "voice_profile_updates"
    op.add_column(
        updates, sa.Column("applied", sa.Boolean(), nullable=False, server_default=sa.true())
    )
    op.add_column(updates, sa.Column("reason", sa.String(30)))
    op.add_column(updates, sa.Column("weight", sa.Float()))
    op.add_column(updates, sa.Column("score", sa.Float()))
    op.add_column(updates, sa.Column("version", sa.Integer()))
    op.add_column(
        updates,
        sa.Column("taught_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )

    op.create_table(
        "voice_profile_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("voice_profiles.user_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("change", sa.String(20), nullable=False),
        sa.Column("embedding_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("anchor_encrypted", sa.LargeBinary()),
        sa.Column("learned_encrypted", sa.LargeBinary()),
        sa.Column("learned_weight", sa.Float(), nullable=False),
        sa.Column("learned_max_weight", sa.Float(), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.Column("recordings", sa.Integer(), nullable=False),
        sa.Column("enrolled_seconds", sa.Float(), nullable=False),
        sa.Column("restored_version", sa.Integer()),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        _org("voice_profile_versions"),
        _created(),
        sa.UniqueConstraint("user_id", "version"),
    )
    _trigger("voice_profile_versions", "organization_id, user_id",
             "'user_id', 'voice_profiles', 'user_id'")  # fmt: skip
    op.execute(
        "INSERT INTO voice_profile_versions (id, user_id, version, change, "
        "embedding_encrypted, anchor_encrypted, learned_weight, learned_max_weight, model, "
        "dimension, samples, recordings, enrolled_seconds, organization_id, created_at) "
        "SELECT gen_random_uuid(), user_id, 1, 'enrolled', embedding_encrypted, "
        "embedding_encrypted, 0, 0, model, dimension, samples, recordings, enrolled_seconds, "
        "organization_id, updated_at FROM voice_profiles"
    )

    op.create_table(
        "speaker_negative_examples",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "suggestion_id",
            sa.Uuid(),
            sa.ForeignKey("speaker_suggestions.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("speaker_label", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column(
            "suggested_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("actual_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("actual_score", sa.Float()),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        _org("speaker_negative_examples"),
        _created(),
    )
    _trigger("speaker_negative_examples", "organization_id, conversation_id",
             "'conversation_id', 'conversations', 'id'")  # fmt: skip

    op.create_table(
        "voice_calibrations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("week", sa.String(10), nullable=False),
        sa.Column("examples", sa.Integer(), nullable=False),
        sa.Column("correct", sa.Integer(), nullable=False),
        sa.Column("threshold_before", sa.Float(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("margin", sa.Float(), nullable=False),
        sa.Column("target_precision", sa.Float(), nullable=False),
        sa.Column("precision", sa.Float()),
        sa.Column("coverage", sa.Float()),
        sa.Column("precision_before", sa.Float()),
        sa.Column("coverage_before", sa.Float()),
        sa.Column("applied", sa.Boolean(), nullable=False),
        sa.Column("note", sa.String(30), nullable=False),
        _org("voice_calibrations"),
        _created(),
    )
    op.create_index(
        "ix_voice_calibrations_org_created", "voice_calibrations", ["organization_id", "created_at"]
    )
    # No parent: the organization is given; the trigger keeps it from changing.
    _trigger("voice_calibrations", "organization_id", "")


def downgrade() -> None:
    op.drop_table("voice_calibrations")
    op.drop_table("speaker_negative_examples")
    op.drop_table("voice_profile_versions")
    for name in ("taught_by", "version", "score", "weight", "reason", "applied"):
        op.drop_column("voice_profile_updates", name)
    for name in (
        "version",
        "learned_max_weight",
        "learned_weight",
        "learned_encrypted",
        "anchor_encrypted",
    ):
        op.drop_column("voice_profiles", name)
