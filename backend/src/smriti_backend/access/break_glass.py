"""Break-glass access (plan tasks 3.5.1, 3.5.2): an admin reads one conversation
for a limited time, with a written reason, and everything is audited.

Granting is immediate (`grant`); the grant is checked by `access.query` in SQL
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

AUDIT_TYPE = "break_glass_read"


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


def grant(
    db: Session, admin: User, conversation_id: uuid.UUID, reason: str, minutes: int
) -> BreakGlassGrant:
    """A new grant (the caller audits and commits). LookupError: no such meeting;
    GrantError: one is already active."""
    if db.get(Conversation, conversation_id) is None:
        raise LookupError("conversation not found")
    if active_grant(db, admin, conversation_id) is not None:
        raise GrantError("an active break-glass grant for this conversation already exists")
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
    return row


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
