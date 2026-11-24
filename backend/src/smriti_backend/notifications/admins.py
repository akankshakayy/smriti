"""Notifications for every active admin (operations: ASR fallback, a rejected
provider key, the credit budget). Ids and numbers only: admins get no meeting
content by default, so payloads never hold titles or text."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import Role, User
from smriti_backend.notifications.models import Notification


def notify_admins(
    db: Session,
    kind: str,
    payload: dict[str, Any],
    *,
    conversation_id: uuid.UUID | None = None,
) -> int:
    """One notification per active admin, in the caller's transaction."""
    admins = db.scalars(
        select(User.id).where(User.role == Role.ADMIN, User.is_active.is_(True))
    ).all()
    for admin_id in admins:
        db.add(
            Notification(
                user_id=admin_id, kind=kind, conversation_id=conversation_id, payload=payload
            )
        )
    return len(admins)
