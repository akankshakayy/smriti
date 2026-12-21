"""Admin changes asked through the Smriti Assistant go through a second admin (plan
11.8 / 11.10, maker-checker 13.1).

The admin who asks confirms the change on screen (the tool approval); that files an
approval request; a different active admin of the same organization approves it in
the Inbox, and only then is it applied, re-checked at that moment. Kinds:

- `assistant_invite`: an account for a colleague (no password; the approving admin
  makes the set-password link on the Users page, so no link is ever stored);
- `assistant_role`: someone's role (never the maker's or the checker's own; never the
  last active admin);
- `assistant_org`: the organization's display name or default summary language
  (sign-in domain, cloud and other security settings have no assistant path).
"""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.agent.tools import ToolContext
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import Role, User
from smriti_backend.governance.models import ApprovalRequest, RequestStatus
from smriti_backend.governance.workflow import (
    DecisionError,
    SelfApprovalError,
    file_request,
    register,
)

INVITE = "assistant_invite"
ROLE = "assistant_role"
ORG = "assistant_org"
NOTICE = "admin_request"


def _other_admins(db: Session, user: User) -> int:
    return (
        db.scalar(
            select(func.count()).where(
                User.organization_id == user.organization_id,
                User.role == Role.ADMIN,
                User.is_active.is_(True),
                User.id != user.id,
            )
        )
        or 0
    )


def describe(db: Session, row: ApprovalRequest) -> str:
    """What the request would do, in plain words (for the Inbox card)."""
    p = row.payload
    if row.kind == INVITE:
        return f"Create an account for {p.get('display_name')} ({p.get('role', 'member')})"
    if row.kind == ROLE:
        person = db.get(User, uuid.UUID(p["user_id"])) if p.get("user_id") else None
        name = person.display_name if person else "someone"
        return f"Make {name} {'an admin' if p.get('role') == 'admin' else 'a member'}"
    if row.kind == ORG:
        names = {"brand_name": "display name", "summary_language": "summary language"}
        return "Change the organization's " + ", ".join(
            f"{names.get(k, k)} to {v}" for k, v in p.items()
        )
    return {
        "admin_grant": "Make someone an admin",
        "break_glass": "Read one meeting under break-glass",
        "meeting_deletion": "Delete a meeting",
    }.get(row.kind, row.kind.replace("_", " "))


def file(ctx: ToolContext, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """File the request (after the maker confirmed it on screen) and tell the other
    admins. Refused when nobody else could ever approve it."""
    from smriti_backend.assistant.acts import ActionRefused
    from smriti_backend.notifications.admins import notify_admins

    if _other_admins(ctx.db, ctx.user) == 0:
        raise ActionRefused(
            "no other admin in your organization can approve this; "
            "do it yourself on the admin pages, or add a second admin first"
        )
    row = file_request(ctx.db, kind, payload, ctx.user)
    record(
        ctx.db,
        actor_id=ctx.user.id,
        action=AuditAction.CREATE,
        resource_type="approval_request",
        resource_id=row.id,
        details={"kind": kind, "via": "assistant"},
    )
    notify_admins(
        ctx.db,
        NOTICE,
        {"request_id": str(row.id), "kind": kind, "summary": describe(ctx.db, row)},
        organization_id=ctx.user.organization_id,
    )
    return {
        "done": "Sent for approval: another admin approves it in their Inbox.",
        "request_id": str(row.id),
    }


def _apply_invite(db: Session, row: ApprovalRequest, checker: User) -> dict[str, Any]:
    from smriti_backend.auth.setup_links import create_invited_user

    p = row.payload
    try:
        user = create_invited_user(
            db,
            display_name=p["display_name"],
            email=p["email"],
            role=Role(p.get("role", "member")),
            organization_id=checker.organization_id,
        )
    except ValueError as exc:  # e-mail or username taken, not an e-mail
        raise DecisionError(str(exc)) from exc
    record(
        db,
        actor_id=checker.id,
        action=AuditAction.CREATE,
        resource_type="user",
        resource_id=user.id,
        details={
            "username": user.username,
            "role": user.role.value,
            "invited": True,
            "email": "set",
            "approval_request_id": str(row.id),
        },
    )
    return {
        "user_id": str(user.id),
        "next": "Make their set-password link on the Users page (New link).",
    }


def _apply_role(db: Session, row: ApprovalRequest, checker: User) -> dict[str, Any]:
    p = row.payload
    user = db.get(User, uuid.UUID(p["user_id"]), with_for_update=True)
    if user is None or not user.is_active or user.organization_id != checker.organization_id:
        raise DecisionError("that account no longer exists or is disabled")
    if user.id in (checker.id, row.requested_by):
        raise SelfApprovalError("nobody approves a change to their own role")
    target = Role(p["role"])
    if user.role == target:
        raise DecisionError(f"already {target.value}")
    if user.role == Role.ADMIN and _other_admins(db, user) == 0:
        raise DecisionError("cannot remove the last active admin")
    before = user.role
    user.role = target
    record(
        db,
        actor_id=checker.id,
        action=AuditAction.EDIT,
        resource_type="user",
        resource_id=user.id,
        details={
            "role": {"from": before.value, "to": target.value},
            "approval_request_id": str(row.id),
        },
    )
    return {"user_id": str(user.id), "role": {"from": before.value, "to": target.value}}


def _apply_org(db: Session, row: ApprovalRequest, checker: User) -> dict[str, Any]:
    from smriti_backend.orgs.models import Organization

    org = db.get(Organization, checker.organization_id, with_for_update=True)
    if org is None:
        raise DecisionError("the organization no longer exists")
    changes: dict[str, Any] = {}
    for name in ("brand_name", "summary_language"):
        if name in row.payload:
            changes[name] = {"from": getattr(org, name), "to": row.payload[name]}
            setattr(org, name, row.payload[name])
    record(
        db,
        actor_id=checker.id,
        action=AuditAction.EDIT,
        resource_type="organization",
        resource_id=org.id,
        details={**changes, "approval_request_id": str(row.id)},
    )
    return {"changed": sorted(changes)}


def pending_for(db: Session, admin: User) -> int:
    """Requests in the admin's organization that they may decide (not their own)."""
    return (
        db.scalar(
            select(func.count()).where(
                ApprovalRequest.organization_id == admin.organization_id,
                ApprovalRequest.status == RequestStatus.PENDING,
                ApprovalRequest.requested_by != admin.id,
            )
        )
        or 0
    )


register(INVITE, _apply_invite)
register(ROLE, _apply_role)
register(ORG, _apply_org)
