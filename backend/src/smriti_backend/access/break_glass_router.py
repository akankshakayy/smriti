"""Break-glass for admins: request time-limited read access to one conversation
with a written reason, list grants (for the weekly review), revoke. Admins only;
everything audited. The grant lasts BREAK_GLASS_MINUTES (default 120). With
BREAK_GLASS_REQUIRES_APPROVAL a second admin must approve it first (maker-checker,
`governance`); the meeting's owner is notified whenever a grant starts."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from smriti_backend.access.break_glass import KIND, GrantError, check_grantable, grant
from smriti_backend.access.models import BreakGlassGrant
from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.governance.models import ApprovalRequest, RequestStatus
from smriti_backend.governance.workflow import file_request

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


class PendingOut(BaseModel):
    """BREAK_GLASS_REQUIRES_APPROVAL: the request waits for a second admin
    (POST /admin/approval-requests/{request_id}/decision)."""

    status: str = "pending_approval"
    request_id: uuid.UUID
    conversation_id: uuid.UUID
    minutes: int


@router.post("", response_model=GrantOut | PendingOut, status_code=status.HTTP_201_CREATED)
def request_access(
    body: GrantIn,
    admin: AdminUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
    response: Response,
) -> GrantOut | PendingOut:
    """Read access to one conversation for BREAK_GLASS_MINUTES. Starts now (201),
    or, with BREAK_GLASS_REQUIRES_APPROVAL, once a different admin approves it
    (202). Either way the meeting's owner is notified when it starts. 404: no
    such conversation; 409: you already have an active grant or a pending request."""
    reason = " ".join(body.reason.split())
    minutes = settings.break_glass_minutes
    try:
        if settings.break_glass_requires_approval:
            check_grantable(db, admin, body.conversation_id)
            pending = db.scalars(
                select(ApprovalRequest).where(
                    ApprovalRequest.kind == KIND,
                    ApprovalRequest.requested_by == admin.id,
                    ApprovalRequest.status == RequestStatus.PENDING,
                    ApprovalRequest.payload["conversation_id"].astext == str(body.conversation_id),
                )
            ).first()
            if pending is not None:
                raise GrantError("a request for this conversation is already waiting")
            req = file_request(
                db,
                KIND,
                {
                    "conversation_id": str(body.conversation_id),
                    "reason": reason,
                    "minutes": minutes,
                },
                admin,
            )
            record(
                db,
                actor_id=admin.id,
                action=AuditAction.CREATE,
                resource_type="approval_request",
                resource_id=req.id,
                details={
                    "kind": KIND,
                    "conversation_id": str(body.conversation_id),
                    "reason": reason,
                    "minutes": minutes,
                },
                request=request,
            )
            db.commit()
            response.status_code = status.HTTP_202_ACCEPTED
            return PendingOut(
                request_id=req.id, conversation_id=body.conversation_id, minutes=minutes
            )
        row = grant(db, admin, body.conversation_id, reason, minutes, request=request)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="conversation not found") from exc
    except GrantError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    return _out(row, _now(db))


@router.get("", response_model=list[GrantOut])
def list_grants(
    admin: AdminUser, db: DbSession, request: Request, active_only: bool = False
) -> list[GrantOut]:
    """Every admin's grants, newest first (for the weekly review)."""
    now = _now(db)
    stmt = (
        select(BreakGlassGrant)
        .where(BreakGlassGrant.organization_id == admin.organization_id)
        .order_by(BreakGlassGrant.created_at.desc())
    )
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
    """End a grant now (any admin of the organization may end any of its grants)."""
    row = db.get(BreakGlassGrant, grant_id, with_for_update=True)
    if row is None or row.organization_id != admin.organization_id:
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
