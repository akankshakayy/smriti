"""recordings: chunks of a track being recorded (resumable upload); recording consent

Revision ID: 0026
Revises: 0025
Create Date: 2026-11-23 01:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("recording_consent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("conversations", sa.Column("recording_consent_by", sa.Uuid(), nullable=True))
    op.add_column(
        "conversations", sa.Column("recording_notice_version", sa.String(length=50), nullable=True)
    )
    op.create_foreign_key(
        "fk_conversations_recording_consent_by", "conversations", "users",
        ["recording_consent_by"], ["id"], ondelete="SET NULL",
    )  # fmt: skip
    op.create_table(
        "track_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column(
            "source",
            sa.Enum(
                "mic",
                "system",
                name="track_source",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),  # fmt: skip
            nullable=False,
        ),
        sa.Column("index", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "source", "index"),
        sa.UniqueConstraint("storage_key"),
    )
    op.create_index(op.f("ix_track_chunks_conversation_id"), "track_chunks", ["conversation_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_track_chunks_conversation_id"), table_name="track_chunks")
    op.drop_table("track_chunks")
    op.drop_constraint("fk_conversations_recording_consent_by", "conversations", type_="foreignkey")
    for column in ("recording_notice_version", "recording_consent_by", "recording_consent_at"):
        op.drop_column("conversations", column)
