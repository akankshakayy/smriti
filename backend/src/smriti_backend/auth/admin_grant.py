"""Making someone an admin (plan 3.10). With ADMIN_GRANT_REQUIRES_APPROVAL the admin
who asks files an "admin_grant" maker-checker request and a different admin approves
it; nobody can make themselves an admin (the API refuses a change to your own role,
and approving a grant for yourself is refused here)."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import Role, User
from smriti_backend.governance.models import ApprovalRequest, RequestStatus
from smriti_backend.governance.workflow import DecisionError, SelfApprovalError, register

KIND = "admin_grant"


def pending_grant(db: Session, user_id: uuid.UUID) -> ApprovalRequest | None:
    return db.scalars(
        select(ApprovalRequest).where(
            ApprovalRequest.kind == KIND,
            ApprovalRequest.status == RequestStatus.PENDING,
            ApprovalRequest.payload["user_id"].astext == str(user_id),
        )
    ).first()


def _apply(db: Session, row: ApprovalRequest, checker: User) -> dict[str, Any]:
    user = db.get(User, uuid.UUID(row.payload["user_id"]), with_for_update=True)
    if user is None or not user.is_active or user.organization_id != checker.organization_id:
        raise DecisionError("that account no longer exists or is disabled")
    if user.id == checker.id:
        raise SelfApprovalError("nobody can approve making themselves an admin")
    if user.role == Role.ADMIN:
        raise DecisionError("already an admin")
    before = user.role.value
    user.role = Role.ADMIN
    return {"user_id": str(user.id), "role": {"from": before, "to": Role.ADMIN.value}}


register(KIND, _apply)
