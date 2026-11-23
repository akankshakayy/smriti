"""Deleting a meeting from its page (plan 13.2.5, 21.6). Only the meeting's owner,
after typing its title. With MEETING_DELETION_REQUIRES_APPROVAL the request waits
for a different person's approval (maker-checker, /admin/approval-requests)."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from smriti_backend.access.dependencies import require_conversation_access
from smriti_backend.access.models import AccessLevel
from smriti_backend.api.deps import AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.deletion import KIND, MeetingBusyError, delete_meeting
from smriti_backend.conversations.models import Conversation
from smriti_backend.governance.models import ApprovalRequest, RequestStatus
from smriti_backend.governance.workflow import file_request

router = APIRouter(tags=["conversations"])

# Owner-level access, with denials audited as attempted deletions.
OwnedConversation = Annotated[
    Conversation, Depends(require_conversation_access(AccessLevel.OWNER, AuditAction.DELETE))
]


class DeleteIn(BaseModel):
    # The meeting's title, typed by the owner to confirm.
    confirm_title: str = Field(max_length=500)


class DeletionOut(BaseModel):
    status: Literal["deleted", "pending_approval", "none"]
    request_id: uuid.UUID | None = None


def _pending(db: DbSession, conversation_id: uuid.UUID) -> ApprovalRequest | None:
    return db.scalars(
        select(ApprovalRequest).where(
            ApprovalRequest.kind == KIND,
            ApprovalRequest.status == RequestStatus.PENDING,
            ApprovalRequest.payload["conversation_id"].astext == str(conversation_id),
        )
    ).first()


def _require_owner(
    conversation: OwnedConversation, user: CurrentUser, factory: SessionFactory, request: Request
) -> None:
    # The meeting's owner, not someone it was shared with at owner level.
    if conversation.owner_id != user.id:
        record_now(
            factory,
            actor_id=user.id,
            action=AuditAction.DELETE,
            resource_type="conversation",
            resource_id=conversation.id,
            outcome=AuditOutcome.DENIED,
            details={"reason": "not the meeting's owner"},
            request=request,
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="only the meeting's owner can delete it"
        )


@router.get("/conversations/{conversation_id}/deletion", response_model=DeletionOut)
def deletion_state(
    conversation: OwnedConversation,
    user: CurrentUser,
    db: DbSession,
    factory: SessionFactory,
    request: Request,
) -> DeletionOut:
    """Whether a deletion request for this meeting waits for approval."""
    _require_owner(conversation, user, factory, request)
    pending = _pending(db, conversation.id)
    return DeletionOut(
        status="pending_approval" if pending else "none",
        request_id=pending.id if pending else None,
    )


@router.post("/conversations/{conversation_id}/delete", response_model=DeletionOut)
def delete_conversation(
    body: DeleteIn,
    conversation: OwnedConversation,
    user: CurrentUser,
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    request: Request,
    response: Response,
) -> DeletionOut:
    """Delete the meeting and everything derived from it (irreversible). 200: deleted;
    202: waiting for a second person's approval; 403: not the owner; 409: a stage is
    running on it; 422: the typed title does not match."""
    _require_owner(conversation, user, factory, request)
    if body.confirm_title.strip() != conversation.title.strip():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="type the meeting's title exactly to confirm",
        )

    if settings.meeting_deletion_requires_approval:
        req = _pending(db, conversation.id) or file_request(
            db, KIND, {"conversation_id": str(conversation.id)}, user
        )
        record(
            db,
            actor_id=user.id,
            action=AuditAction.CREATE,
            resource_type="approval_request",
            resource_id=req.id,
            details={"kind": KIND, "meeting_id": str(conversation.id)},
            request=request,
        )
        db.commit()
        response.status_code = status.HTTP_202_ACCEPTED
        return DeletionOut(status="pending_approval", request_id=req.id)

    try:
        delete_meeting(db, conversation, user)
    except MeetingBusyError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    return DeletionOut(status="deleted")
