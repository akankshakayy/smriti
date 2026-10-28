import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum


class AccessLevel(StrEnum):
    """Ordered from least to most privileged. OWNER comes from conversations.owner_id."""

    VIEWER = "viewer"
    EDITOR = "editor"
    OWNER = "owner"

    @property
    def rank(self) -> int:
        return list(AccessLevel).index(self)

    def at_least(self) -> list["AccessLevel"]:
        return [level for level in AccessLevel if level.rank >= self.rank]


class ConversationAccess(Base):
    """A grant of access to one conversation for one user (sharing)."""

    __tablename__ = "conversation_access"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    level: Mapped[AccessLevel] = mapped_column(str_enum(AccessLevel, "access_level"))
    granted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
