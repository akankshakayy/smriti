import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select

from smriti_backend.access.break_glass import audit_reads
from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import DbSession, SessionFactory
from smriti_backend.audit.logger import record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import Conversation


def require_conversation_access(
    level: AccessLevel = AccessLevel.VIEWER,
    action: AuditAction = AuditAction.READ,
) -> Callable[..., Conversation]:
    """FastAPI dependency: the `conversation_id` path parameter's conversation, if
    the current user has `level` access; otherwise 404 (no access at all, so its
    existence is not revealed) or 403 (can see it, but not at this level).
    Denials are written to the audit log as `action`.
    """

    def dependency(
        conversation_id: uuid.UUID,
        user: CurrentUser,
        db: DbSession,
        factory: SessionFactory,
        request: Request,
    ) -> Conversation:
        def find(required: AccessLevel) -> Conversation | None:
            stmt = select(Conversation).where(Conversation.id == conversation_id)
            return db.scalars(restrict_to_accessible(stmt, user, Conversation.id, required)).first()

        conversation = find(level)
        if conversation is not None:
            if user.role == Role.ADMIN:
                # Own transaction: the read is on record even if the request fails later.
                with factory.begin() as session:
                    audit_reads(
                        session, user, [conversation.id], via="conversation", request=request
                    )
            return conversation

        visible = level != AccessLevel.VIEWER and find(AccessLevel.VIEWER) is not None
        record_now(
            factory,
            actor_id=user.id,
            action=action,
            resource_type="conversation",
            resource_id=conversation_id,
            outcome=AuditOutcome.DENIED,
            details={"required_level": level.value},
            request=request,
        )
        if visible:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail=f"{level.value} access required")
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="conversation not found")

    return dependency


ViewableConversation = Annotated[Conversation, Depends(require_conversation_access())]
EditableConversation = Annotated[
    Conversation, Depends(require_conversation_access(AccessLevel.EDITOR, AuditAction.EDIT))
]
OwnedConversation = Annotated[
    Conversation, Depends(require_conversation_access(AccessLevel.OWNER, AuditAction.SHARE))
]
