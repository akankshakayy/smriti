"""Your notifications (newest first) and marking one read. Audited."""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.notifications.kinds import shown
from smriti_backend.notifications.models import Notification

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    kind: str
    conversation_id: uuid.UUID | None
    payload: dict[str, Any]
    read_at: datetime | None


@router.get("", response_model=list[NotificationOut])
def my_notifications(
    user: CurrentUser, db: DbSession, request: Request, unread_only: bool = False
) -> list[Notification]:
    stmt = (
        select(Notification)
        .where(Notification.user_id == user.id, shown(db, user.id))
        .order_by(Notification.created_at.desc())
        .limit(200)
    )
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    rows = list(db.scalars(stmt))
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="notification",
        details={"count": len(rows), "unread_only": unread_only},
        request=request,
    )
    db.commit()
    return rows


@router.post("/{notification_id}/read", response_model=NotificationOut)
def mark_read(
    notification_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> Notification:
    row = db.get(Notification, notification_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="notification not found")
    if row.read_at is None:
        row.read_at = datetime.now(UTC)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="notification",
        resource_id=row.id,
        details={"read": True},
        request=request,
    )
    db.commit()
    return row
