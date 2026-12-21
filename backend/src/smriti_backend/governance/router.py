"""Approval requests (maker-checker, plan task 13.1): admins list them and decide
other admins' requests. Deciding your own is refused (403) and audited."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from smriti_backend.access import break_glass  # noqa: F401  (registers the "break_glass" kind)
from smriti_backend.api.deps import DbSession, SessionFactory
from smriti_backend.assistant import admin_changes  # registers the assistant_* kinds
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth import admin_grant  # noqa: F401  (registers "admin_grant")
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.auth.models import User
from smriti_backend.conversations import deletion  # noqa: F401  (registers "meeting_deletion")
from smriti_backend.governance.models import ApprovalRequest, RequestStatus
from smriti_backend.governance.workflow import DecisionError, SelfApprovalError, decide

router = APIRouter(prefix="/admin/approval-requests", tags=["admin"])


class RequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    kind: str
    payload: dict[str, Any]
    requested_by: uuid.UUID
    status: RequestStatus
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    comment: str | None
    result: dict[str, Any] | None
    # What it would do, in plain words, and who asked (for the Inbox card).
    summary: str = ""
    requested_by_name: str | None = None
    can_decide: bool = False


def _out(db: DbSession, row: ApprovalRequest, admin: User) -> RequestOut:
    out = RequestOut.model_validate(row)
    out.summary = admin_changes.describe(db, row)
    maker = db.get(User, row.requested_by)
    out.requested_by_name = maker.display_name if maker else None
    out.can_decide = row.status == RequestStatus.PENDING and row.requested_by != admin.id
    return out


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=2000)


@router.get("", response_model=list[RequestOut])
def list_requests(
    admin: AdminUser,
    db: DbSession,
    request: Request,
    request_status: Annotated[RequestStatus | None, Query(alias="status")] = None,
) -> list[RequestOut]:
    stmt = (
        select(ApprovalRequest)
        .where(ApprovalRequest.organization_id == admin.organization_id)
        .order_by(ApprovalRequest.created_at.desc())
        .limit(500)
    )
    if request_status is not None:
        stmt = stmt.where(ApprovalRequest.status == request_status)
    rows = list(db.scalars(stmt))
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="approval_request",
        details={"count": len(rows), "status": request_status.value if request_status else None},
        request=request,
    )
    outs = [_out(db, row, admin) for row in rows]
    db.commit()
    return outs


@router.post("/{request_id}/decision", response_model=RequestOut)
def decide_request(
    request_id: uuid.UUID,
    body: DecisionIn,
    admin: AdminUser,
    db: DbSession,
    factory: SessionFactory,
    request: Request,
) -> RequestOut:
    """Approve (the change is applied now) or reject another admin's request.
    403: it is your own; 404: no such request (or another organization's); 409:
    already decided or can no longer be applied."""
    found = db.get(ApprovalRequest, request_id)
    if found is None or found.organization_id != admin.organization_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="request not found")
    try:
        row = decide(
            db,
            request_id,
            admin,
            approve=body.decision == "approve",
            comment=body.comment,
        )
    except SelfApprovalError as exc:
        db.rollback()
        record_now(
            factory,
            actor_id=admin.id,
            action=AuditAction.EDIT,
            resource_type="approval_request",
            resource_id=request_id,
            outcome=AuditOutcome.DENIED,
            details={"reason": "maker cannot be checker", "decision": body.decision},
            request=request,
        )
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="request not found") from exc
    except DecisionError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.EDIT,
        resource_type="approval_request",
        resource_id=row.id,
        details={
            "kind": row.kind,
            "decision": body.decision,
            "requested_by": str(row.requested_by),
            "result": row.result,
        },
        request=request,
    )
    out = _out(db, row, admin)
    db.commit()
    return out
