"""Daily meeting e-mail (plan 18.6): a person's recipient list, each meeting's
permission and grouping, and the e-mails sent (numbers only).

Revision ID: 0062
Revises: 0061
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None

STATES = ("asked", "approved", "declined", "sent")


def _org() -> sa.Column:
    return sa.Column(
        "organization_id",
        sa.Uuid(),
        sa.ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )


def _user() -> sa.Column:
    return sa.Column(
        "user_id",
        sa.Uuid(),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def _created(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "meeting_email_recipients",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _user(),
        sa.Column("address", sa.String(254), nullable=False),
        sa.Column("name", sa.String(120)),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        _org(),
        _created(),
    )
    op.create_index(
        "uq_meeting_email_recipient",
        "meeting_email_recipients",
        ["user_id", sa.text("lower(address)")],
        unique=True,
    )
    op.create_table(
        "meeting_email_sends",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _user(),
        _created(),
        sa.Column("meetings", sa.Integer(), nullable=False),
        sa.Column("recipients", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("error_type", sa.String(80)),
        _org(),
        sa.CheckConstraint("status IN ('sent', 'failed')", name="meeting_email_send_status"),
    )
    op.create_table(
        "meeting_emails",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        _user(),
        sa.Column(
            "state",
            sa.Enum(
                *STATES,
                name="meeting_email_state",
                native_enum=False,
                create_constraint=True,
                length=12,
            ),
            nullable=False,
        ),
        sa.Column(
            "recipient_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("group_no", sa.Integer()),
        _created("asked_at"),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column(
            "send_id", sa.Uuid(), sa.ForeignKey("meeting_email_sends.id", ondelete="SET NULL")
        ),
        _org(),
    )
    op.create_index("ix_meeting_emails_user_state", "meeting_emails", ["user_id", "state"])
    for table in ("meeting_email_recipients", "meeting_email_sends"):
        op.execute(
            f"CREATE TRIGGER smriti_org_{table} BEFORE INSERT OR UPDATE OF "
            f"organization_id, user_id ON {table} FOR EACH ROW EXECUTE FUNCTION "
            "smriti_fill_org('user_id', 'users', 'id')"
        )
    op.execute(
        "CREATE TRIGGER smriti_org_meeting_emails BEFORE INSERT OR UPDATE OF "
        "organization_id, conversation_id, user_id ON meeting_emails FOR EACH ROW "
        "EXECUTE FUNCTION smriti_fill_org('conversation_id', 'conversations', 'id', "
        "'user_id', 'users', 'id')"
    )


def downgrade() -> None:
    op.drop_table("meeting_emails")
    op.drop_table("meeting_email_sends")
    op.drop_index("uq_meeting_email_recipient", table_name="meeting_email_recipients")
    op.drop_table("meeting_email_recipients")
