"""Reading personal preferences (plan 14.8), for the API and the worker."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.conversations.models import Conversation
from smriti_backend.home.models import (
    ActionBoardView,
    HomePage,
    NotificationChannel,
    UserPreferences,
)
from smriti_backend.settings import get_settings


def get_preferences(
    db: Session, user_id: uuid.UUID, *, create: bool = False
) -> UserPreferences | None:
    row = db.get(UserPreferences, user_id)
    if row is None and create:
        row = UserPreferences(
            user_id=user_id,
            notification_channel=NotificationChannel.IN_APP.value,
            home_page=HomePage.MY_SMRITI.value,
            action_board_view=ActionBoardView.MINE.value,
        )
        db.add(row)
        db.flush()
    return row


def preferences_of(row: UserPreferences | None) -> dict[str, Any]:
    """The effective values (defaults where nothing was saved)."""
    return {
        "summary_language": row.summary_language if row else None,
        "notification_channel": row.notification_channel if row else NotificationChannel.IN_APP,
        "digest_time": row.digest_time if row else None,
        "home_page": row.home_page if row else HomePage.MY_SMRITI,
        "action_board_view": row.action_board_view if row else ActionBoardView.MINE,
        "default_summary_language": get_settings().summary_language,
        "time_zone": row.time_zone if row else None,
        "default_time_zone": get_settings().local_timezone,
        "muted_notifications": list(row.muted_notifications or []) if row else [],
        "voice_enabled": row.voice_enabled if row else True,
    }


def summary_language_for(db: Session, conversation_id: uuid.UUID, default: str) -> str:
    """The language new summaries of a meeting are written in: its owner's choice,
    else the meeting's organization's (10.18: English unless its admins chose
    otherwise), else `default` (SUMMARY_LANGUAGE)."""
    chosen = db.scalar(
        select(UserPreferences.summary_language)
        .join(Conversation, Conversation.owner_id == UserPreferences.user_id)
        .where(Conversation.id == conversation_id)
    )
    return chosen or organization_language(db, conversation_id) or default


def organization_language(db: Session, conversation_id: uuid.UUID) -> str | None:
    """The meeting's organization's summary language, if it set one."""
    from smriti_backend.orgs.models import Organization

    return db.scalar(
        select(Organization.summary_language)
        .join(Conversation, Conversation.organization_id == Organization.id)
        .where(Conversation.id == conversation_id)
    )
