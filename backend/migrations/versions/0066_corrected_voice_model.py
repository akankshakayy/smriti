"""The corrected voice model (plan 10.73): what a voiceprint learned, and an
organization's calibrated threshold, belong to the voice model they were made with.

Revision ID: 0066
Revises: 0065
"""

import sqlalchemy as sa
from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None

OLD_MODEL = "sherpa-onnx:wespeaker_en_voxceleb_resnet34_LM"
UNIQUE = "voice_profile_updates_user_id_conversation_id_speaker_label_key"


def _unique_name() -> str:
    """The unique constraint's real name (it was created without one)."""
    inspector = sa.inspect(op.get_bind())
    for c in inspector.get_unique_constraints("voice_profile_updates"):
        if {"user_id", "conversation_id", "speaker_label"} <= set(c["column_names"]):
            return str(c["name"])
    raise RuntimeError("voice_profile_updates has no unique constraint")


def upgrade() -> None:
    for table in ("voice_profile_updates", "voice_calibrations"):
        op.add_column(
            table,
            sa.Column("model", sa.String(200), nullable=False, server_default=OLD_MODEL),
        )
        op.alter_column(table, "model", server_default=None)
    op.drop_constraint(_unique_name(), "voice_profile_updates", type_="unique")
    op.create_unique_constraint(
        "uq_voice_profile_updates_once",
        "voice_profile_updates",
        ["user_id", "conversation_id", "speaker_label", "model"],
    )


def downgrade() -> None:
    # Rows of another model cannot live under the old constraint.
    for table in ("voice_profile_updates", "voice_calibrations"):
        op.execute(sa.text(f"DELETE FROM {table} WHERE model <> :m").bindparams(m=OLD_MODEL))
    op.drop_constraint("uq_voice_profile_updates_once", "voice_profile_updates", type_="unique")
    op.create_unique_constraint(
        UNIQUE, "voice_profile_updates", ["user_id", "conversation_id", "speaker_label"]
    )
    for table in ("voice_profile_updates", "voice_calibrations"):
        op.drop_column(table, "model")
