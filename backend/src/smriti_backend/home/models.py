"""Personal preferences (plan 14.8). The theme stays on `users.ui_theme`."""

import uuid
from datetime import datetime, time
from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, Time, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class SummaryLanguage(StrEnum):
    """The language new summaries of my meetings are written in (None: the org's
    SUMMARY_LANGUAGE). Values are what the summary prompt receives."""

    ENGLISH = "English"
    HINDI = "Hindi"


class NotificationChannel(StrEnum):
    # Only in-app delivery exists today; the others are saved for zero UI later.
    IN_APP = "in_app"
    EMAIL = "email"
    TEAMS = "teams"


class HomePage(StrEnum):
    MY_SMRITI = "my_smriti"
    CONVERSATIONS = "conversations"


class ActionBoardView(StrEnum):
    MINE = "mine"
    ALL = "all"
    MEETING = "meeting"


class UserPreferences(OrgScoped, Base):
    __tablename__ = "user_preferences"
    __table_args__ = (
        CheckConstraint(
            "summary_language IS NULL OR summary_language IN ('English', 'Hindi')",
            name="ck_user_preferences_summary_language",
        ),
        CheckConstraint(
            "notification_channel IN ('in_app', 'email', 'teams')",
            name="ck_user_preferences_notification_channel",
        ),
        CheckConstraint(
            "home_page IN ('my_smriti', 'conversations')", name="ck_user_preferences_home_page"
        ),
        CheckConstraint(
            "action_board_view IN ('mine', 'all', 'meeting')",
            name="ck_user_preferences_action_board_view",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    summary_language: Mapped[str | None] = mapped_column(String(20))
    notification_channel: Mapped[str] = mapped_column(
        String(20), default=NotificationChannel.IN_APP.value, server_default="in_app"
    )
    # Local time (LOCAL_TIMEZONE) for a daily digest; None: no digest.
    digest_time: Mapped[time | None] = mapped_column(Time())
    home_page: Mapped[str] = mapped_column(
        String(20), default=HomePage.MY_SMRITI.value, server_default="my_smriti"
    )
    action_board_view: Mapped[str] = mapped_column(
        String(20), default=ActionBoardView.MINE.value, server_default="mine"
    )
    # IANA time zone for showing times (plan 14.13); None: LOCAL_TIMEZONE.
    time_zone: Mapped[str | None] = mapped_column(String(64))
    # Notification kinds this person turned off (notifications.kinds.MUTABLE only).
    muted_notifications: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    # Plan 18.10: the voice assistant (Talk to Smriti on open, the mic); off = no voice.
    voice_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
