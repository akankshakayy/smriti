"""Break-glass access (plan tasks 3.5.1, 3.5.2): an admin reads one conversation
for a limited time, with a written reason, and everything is audited.

Granting is immediate (`grant`), or, with BREAK_GLASS_REQUIRES_APPROVAL, filed as
a maker-checker request (`governance.workflow`, kind "break_glass") that starts
the grant only when a different admin approves it. Whenever a grant starts, the
meeting's owner gets an in-app notification. The grant is checked by `access.query` in SQL
on every request, so it stops working by itself when it expires or is revoked.
Reads through a grant are audited with `audit_reads`, called by every reader:
the conversation routes (`access.dependencies`), the conversation list, search,
the agent's search tool and Q&A answers. Each entry names the grant, so a
weekly review can see what was read under which reason.
"""

import uuid
from collections.abc import Iterable
from datetime import timedelta

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.access.models import BreakGlassGrant
from smriti_backend.access.query import active_break_glass, direct_conversation_ids
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import Conversation
from smriti_backend.governance.models import ApprovalRequest
from smriti_backend.governance.workflow import DecisionError, register
from smriti_backend.guardrails.output import for_channel
from smriti_backend.notifications.models import Notification

AUDIT_TYPE = "break_glass_read"
# The approval kind (maker-checker) when BREAK_GLASS_REQUIRES_APPROVAL is on.
KIND = "break_glass"


class GrantError(Exception):
    pass


def active_grant(db: Session, admin: User, conversation_id: uuid.UUID) -> BreakGlassGrant | None:
    return db.scalars(
        select(BreakGlassGrant).where(
            BreakGlassGrant.admin_id == admin.id,
            BreakGlassGrant.conversation_id == conversation_id,
            BreakGlassGrant.revoked_at.is_(None),
            BreakGlassGrant.expires_at > func.now(),
        )
    ).first()


def check_grantable(db: Session, admin: User, conversation_id: uuid.UUID) -> Conversation:
    """LookupError: no such meeting; GrantError: `admin` already has an active grant."""
    conversation = db.get(Conversation, conversation_id)
    if conversation is None or conversation.organization_id != admin.organization_id:
        raise LookupError("conversation not found")  # another organization's: not found
    if active_grant(db, admin, conversation_id) is not None:
        raise GrantError("an active break-glass grant for this conversation already exists")
    return conversation


def grant(
    db: Session,
    admin: User,
    conversation_id: uuid.UUID,
    reason: str,
    minutes: int,
    *,
    approved_by: User | None = None,
    request_id: uuid.UUID | None = None,
    request: Request | None = None,
) -> BreakGlassGrant:
    """Start a grant now: audited, and the meeting's owner is notified (the caller
    commits). LookupError: no such meeting; GrantError: one is already active."""
    conversation = check_grantable(db, admin, conversation_id)
    row = BreakGlassGrant(
        id=uuid.uuid4(),
        conversation_id=conversation_id,
        admin_id=admin.id,
        reason=reason,
        # The database's clock: the one every access check compares against.
        expires_at=db.scalar(select(func.now())) + timedelta(minutes=minutes),
    )
    db.add(row)
    db.flush()
    details: dict[str, object] = {
        "conversation_id": str(conversation_id),
        "reason": reason,
        "minutes": minutes,
        "expires_at": row.expires_at.isoformat(),
    }
    if approved_by is not None:
        details |= {"approved_by": str(approved_by.id), "approval_request_id": str(request_id)}
    record(
        db,
        actor_id=approved_by.id if approved_by else admin.id,
        action=AuditAction.CREATE,
        resource_type="break_glass_grant",
        resource_id=row.id,
        details=details,
        request=request,
    )
    # The owner always learns that someone read their meeting under break-glass.
    db.add(
        Notification(
            user_id=conversation.owner_id,
            kind="break_glass_started",
            conversation_id=conversation_id,
            # Everything that leaves the app goes through the channel guard (6.4).
            payload=for_channel(
                {
                    "kind": "break_glass_started",
                    "grant_id": str(row.id),
                    "admin_id": str(admin.id),
                    "admin_username": admin.username,
                    "reason": reason,
                    "expires_at": row.expires_at.isoformat(),
                    "approved_by": str(approved_by.id) if approved_by else None,
                }
            ),
        )
    )
    return row


def _apply_request(db: Session, req: ApprovalRequest, checker: User) -> dict[str, object]:
    """Maker-checker: a second admin approved `req`; the grant starts now."""
    maker = db.get(User, req.requested_by)
    if maker is None or not maker.is_active or maker.role != Role.ADMIN:
        raise DecisionError("the requester is no longer an active admin")
    try:
        row = grant(
            db,
            maker,
            uuid.UUID(req.payload["conversation_id"]),
            req.payload["reason"],
            int(req.payload["minutes"]),
            approved_by=checker,
            request_id=req.id,
        )
    except (LookupError, GrantError) as exc:
        raise DecisionError(str(exc)) from exc
    return {"grant_id": str(row.id), "expires_at": row.expires_at.isoformat()}


register(KIND, _apply_request)


def grants_used(
    db: Session, user: User, conversation_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """{conversation id: grant id} for the conversations `user` can open only
    through an active break-glass grant."""
    ids = {uuid.UUID(str(c)) for c in conversation_ids}
    if user.role != Role.ADMIN or not ids:
        return {}
    direct = set(
        db.scalars(
            select(Conversation.id).where(
                Conversation.id.in_(ids), Conversation.id.in_(direct_conversation_ids(user))
            )
        )
    )
    rows = db.execute(
        select(BreakGlassGrant.conversation_id, BreakGlassGrant.id).where(
            BreakGlassGrant.admin_id == user.id,
            BreakGlassGrant.conversation_id.in_(ids - direct),
            BreakGlassGrant.conversation_id.in_(active_break_glass(user)),
            BreakGlassGrant.revoked_at.is_(None),
        )
    ).all()
    return {cid: gid for cid, gid in rows}


def audit_reads(
    db: Session,
    user: User,
    conversation_ids: Iterable[uuid.UUID],
    *,
    via: str,
    request: Request | None = None,
) -> int:
    """One audit entry per conversation read through break-glass (added to `db`;
    the caller commits). Returns how many."""
    used = grants_used(db, user, conversation_ids)
    for cid, gid in sorted(used.items()):
        record(
            db,
            actor_id=user.id,
            action=AuditAction.READ,
            resource_type=AUDIT_TYPE,
            resource_id=cid,
            details={
                "grant_id": str(gid),
                "via": via,
                "path": request.url.path if request is not None else None,
            },
            request=request,
        )
    return len(used)
