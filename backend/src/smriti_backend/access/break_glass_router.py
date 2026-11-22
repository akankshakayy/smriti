"""Break-glass for admins: request time-limited read access to one conversation
with a written reason, list grants (for the weekly review), revoke. Admins only;
everything audited. The grant lasts BREAK_GLASS_MINUTES (default 120)."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from smriti_backend.access.break_glass import GrantError, grant
from smriti_backend.access.models import BreakGlassGrant
from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser

router = APIRouter(prefix="/admin/break-glass", tags=["admin"])


class GrantIn(BaseModel):
    conversation_id: uuid.UUID
    # Why the content must be read: kept with the grant and in the audit log.
    reason: str = Field(min_length=20, max_length=2000)


class GrantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    admin_id: uuid.UUID
    reason: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    revoked_by: uuid.UUID | None
    active: bool = False


def _out(row: BreakGlassGrant, now: datetime) -> GrantOut:
    out = GrantOut.model_validate(row)
    out.active = row.revoked_at is None and row.expires_at > now
    return out


def _now(db: DbSession) -> datetime:
    return db.scalar(select(func.now()))  # the clock the access check uses


@router.post("", response_model=GrantOut, status_code=status.HTTP_201_CREATED)
def request_access(
    body: GrantIn, admin: AdminUser, db: DbSession, settings: AppSettings, request: Request
) -> GrantOut:
    """Read access to one conversation for BREAK_GLASS_MINUTES, starting now.
    404: no such conversation; 409: you already have an active grant for it."""
    reason = " ".join(body.reason.split())
    try:
        row = grant(db, admin, body.conversation_id, reason, settings.break_glass_minutes)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="conversation not found") from exc
    except GrantError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.CREATE,
        resource_type="break_glass_grant",
        resource_id=row.id,
        details={
            "conversation_id": str(row.conversation_id),
            "reason": reason,
            "minutes": settings.break_glass_minutes,
            "expires_at": row.expires_at.isoformat(),
        },
        request=request,
    )
    db.commit()
    return _out(row, _now(db))


@router.get("", response_model=list[GrantOut])
def list_grants(
    admin: AdminUser, db: DbSession, request: Request, active_only: bool = False
) -> list[GrantOut]:
    """Every admin's grants, newest first (for the weekly review)."""
    now = _now(db)
    stmt = select(BreakGlassGrant).order_by(BreakGlassGrant.created_at.desc())
    if active_only:
        stmt = stmt.where(BreakGlassGrant.revoked_at.is_(None), BreakGlassGrant.expires_at > now)
    rows = db.scalars(stmt.limit(500)).all()
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="break_glass_grant",
        details={"list": True, "active_only": active_only, "count": len(rows)},
        request=request,
    )
    db.commit()
    return [_out(r, now) for r in rows]


@router.post("/{grant_id}/revoke", response_model=GrantOut)
def revoke(grant_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request) -> GrantOut:
    """End a grant now (any admin may end any grant)."""
    row = db.get(BreakGlassGrant, grant_id, with_for_update=True)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="grant not found")
    now = _now(db)
    if row.revoked_at is None and row.expires_at > now:
        row.revoked_at = now
        row.revoked_by = admin.id
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.EDIT,
        resource_type="break_glass_grant",
        resource_id=row.id,
        details={"revoked": True, "conversation_id": str(row.conversation_id)},
        request=request,
    )
    db.commit()
    return _out(row, now)
