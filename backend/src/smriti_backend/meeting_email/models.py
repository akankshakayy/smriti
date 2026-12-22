"""Daily meeting e-mail (plan 18.6).

- `meeting_email_recipients`: a person's own list of addresses (it changes over time;
  a removed address simply stops getting e-mails).
- `meeting_emails`: one row per meeting: did its owner allow sending it, to which of
  their recipients, into which e-mail of the evening it goes (`group_no`), and when it
  was sent. Cascades with the meeting; holds ids and states only, never text.
- `meeting_email_sends`: one row per e-mail batch that went out (or failed): numbers
  and an error type only.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class EmailRecipient(OrgScoped, Base):
    __tablename__ = "meeting_email_recipients"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    address: Mapped[str] = mapped_column(String(254))
    name: Mapped[str | None] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MeetingEmailState(StrEnum):
    ASKED = "asked"  # waiting for the owner's yes or no
    APPROVED = "approved"  # goes out in the next evening's e-mail
    DECLINED = "declined"
    SENT = "sent"


class MeetingEmail(OrgScoped, Base):
    __tablename__ = "meeting_emails"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), unique=True
    )
    # The meeting's owner, who decides.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    state: Mapped[MeetingEmailState] = mapped_column(
        Enum(
            MeetingEmailState,
            name="meeting_email_state",
            native_enum=False,
            create_constraint=True,
            length=12,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    # Ids from the owner's recipient list chosen for this meeting.
    recipient_ids: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    # Which e-mail of the evening it goes in; NULL = the owner has not said yet.
    group_no: Mapped[int | None] = mapped_column(Integer)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    send_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("meeting_email_sends.id", ondelete="SET NULL")
    )


class EmailSend(OrgScoped, Base):
    __tablename__ = "meeting_email_sends"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    meetings: Mapped[int] = mapped_column(Integer)
    recipients: Mapped[int] = mapped_column(Integer)
    # sent | failed
    status: Mapped[str] = mapped_column(String(10))
    error_type: Mapped[str | None] = mapped_column(String(80))
