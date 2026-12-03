"""Continue an interrupted recording, or add audio (plan 10.22).

- `conversations.recording_parts`: how many parts the recording has (1 until the owner
  continues it); the open part is the last one.
- `audio_tracks.part` / `track_chunks.part`: which part a track (or chunk) belongs to;
  one track per (meeting, source, part), each still immutable.
- `transcripts.audio_parts`: how many parts a raw version covers (so a later part is
  transcribed alone and added to it).
- `track_audio`: a source's parts joined into one timeline (derived, 16 kHz mono WAV;
  the originals stay as they are), with each part's start; cascades with the meeting.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-03 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("recording_parts", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "audio_tracks", sa.Column("part", sa.Integer(), server_default="0", nullable=False)
    )
    op.drop_constraint("audio_tracks_conversation_id_source_key", "audio_tracks", type_="unique")
    op.create_unique_constraint(
        "uq_audio_tracks_part", "audio_tracks", ["conversation_id", "source", "part"]
    )
    op.add_column(
        "track_chunks", sa.Column("part", sa.Integer(), server_default="0", nullable=False)
    )
    op.drop_constraint(
        "track_chunks_conversation_id_source_index_key", "track_chunks", type_="unique"
    )
    op.create_unique_constraint(
        "uq_track_chunks_part", "track_chunks", ["conversation_id", "source", "part", "index"]
    )
    op.add_column(
        "transcripts",
        sa.Column("audio_parts", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_table(
        "track_audio",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "source",
            sa.Enum(
                "mic",
                "system",
                name="track_source",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("parts", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(500), nullable=False, unique=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False),
        # Where each part starts on the joined timeline (ms), part 0 first.
        sa.Column("offsets_ms", postgresql.JSONB(), nullable=False),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey(
                "organizations.id", ondelete="RESTRICT", name="fk_track_audio_organization_id"
            ),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("conversation_id", "source", "parts", name="uq_track_audio_parts"),
    )
    op.execute(
        "CREATE TRIGGER smriti_org_track_audio BEFORE INSERT OR UPDATE OF "
        "organization_id, conversation_id ON track_audio FOR EACH ROW "
        "EXECUTE FUNCTION smriti_fill_org('conversation_id', 'conversations', 'id')"
    )


def downgrade() -> None:
    op.drop_table("track_audio")
    op.drop_column("transcripts", "audio_parts")
    op.execute("DELETE FROM track_chunks WHERE part > 0")
    op.drop_constraint("uq_track_chunks_part", "track_chunks", type_="unique")
    op.create_unique_constraint(
        "track_chunks_conversation_id_source_index_key",
        "track_chunks",
        ["conversation_id", "source", "index"],
    )
    op.drop_column("track_chunks", "part")
    # Later parts cannot be represented without the column: they are dropped from the
    # table (their files stay in Storage).
    op.execute("DELETE FROM audio_tracks WHERE part > 0")
    op.drop_constraint("uq_audio_tracks_part", "audio_tracks", type_="unique")
    op.create_unique_constraint(
        "audio_tracks_conversation_id_source_key", "audio_tracks", ["conversation_id", "source"]
    )
    op.drop_column("audio_tracks", "part")
    op.drop_column("conversations", "recording_parts")
