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
    organization_id: uuid.UUID | None = None,
) -> int:
    """One notification per active admin of the meeting's organization, or of
    `organization_id` (neither: the operator organization, for install-wide matters),
    in the caller's transaction."""
    from smriti_backend.conversations.models import Conversation
    from smriti_backend.orgs.config import operator

    meeting = db.get(Conversation, conversation_id) if conversation_id else None
    if meeting is not None:
        org_id = meeting.organization_id
    else:
        org_id = organization_id if organization_id is not None else operator(db).id
    admins = db.scalars(
        select(User.id).where(
            User.role == Role.ADMIN, User.is_active.is_(True), User.organization_id == org_id
        )
    ).all()
    for admin_id in admins:
        db.add(
            Notification(
                user_id=admin_id, kind=kind, conversation_id=conversation_id, payload=payload
            )
        )
    return len(admins)
