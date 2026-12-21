"""The Smriti Assistant's API (plan 11.7): send a message (202, answered by the worker
through the job queue), read your own messages. Only the person who wrote a message
ever sees it."""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from smriti_backend.api.deps import AppJobQueue, AppSettings, DbSession
from smriti_backend.assistant import guide
from smriti_backend.assistant.models import AssistantMessage, MessageStatus
from smriti_backend.assistant.views import ActionOut, action_outs
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import Role, User
from smriti_backend.killswitch.service import ai_enabled

router = APIRouter(prefix="/assistant", tags=["assistant"])
STAGE = "assistant_reply"


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    page: str | None = Field(default=None, max_length=300)
    thread_id: uuid.UUID | None = None

    @field_validator("page")
    @classmethod
    def app_path(cls, value: str | None) -> str | None:
        # A path inside the app only (never a full URL or anything to follow).
        if value is None:
            return None
        value = value.split("?")[0].split("#")[0]
        if not value.startswith("/") or value.startswith("//"):
            raise ValueError("page must be a path inside the app")
        return value


class SectionLink(BaseModel):
    id: str
    title: str
    link: str


class AnswerItem(BaseModel):
    text: str
    sections: list[SectionLink]


class MessageOut(BaseModel):
    id: uuid.UUID
    thread_id: uuid.UUID
    text: str
    page: str | None
    status: MessageStatus
    answer: list[AnswerItem]
    follow_up: str | None
    error: str | None
    # 11.8: how it was handled (help / act / ask / refuse), a short line, and actions.
    mode: str | None = None
    say: str | None = None
    actions: list[ActionOut] = []
    created_at: datetime
    finished_at: datetime | None


class GuideSectionOut(BaseModel):
    id: str
    title: str
    route: str
    who: str
    body: str


def _out(db: Session, user: User, row: AssistantMessage) -> MessageOut:
    # A stopped run says why in plain words; other errors only their kind.
    error = row.error if row.status == MessageStatus.STOPPED else None
    if row.status == MessageStatus.FAILED:
        error = "The assistant could not answer this time. Please try again."
    return MessageOut(
        id=row.id,
        thread_id=row.thread_id,
        text=row.text,
        page=row.page,
        status=row.status,
        answer=[AnswerItem.model_validate(a) for a in (row.answer or [])],
        follow_up=row.follow_up,
        error=error,
        created_at=row.created_at,
        finished_at=row.finished_at,
        mode=row.mode,
        say=row.say,
        actions=action_outs(db, user, row.actions),
    )


@router.post("/messages", response_model=MessageOut, status_code=status.HTTP_202_ACCEPTED)
def send_message(
    body: MessageIn,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    settings: AppSettings,
    request: Request,
) -> MessageOut:
    if not ai_enabled(db):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI features are switched off by an administrator",
        )
    sent = db.scalar(
        select(func.count()).where(
            AssistantMessage.user_id == user.id,
            AssistantMessage.created_at > func.now() - text("interval '1 hour'"),
        )
    )
    if (sent or 0) >= settings.assistant_messages_per_user_per_hour:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many assistant messages this hour; try again later",
        )
    thread = body.thread_id or uuid.uuid4()
    if body.thread_id is not None:
        owner = db.scalar(
            select(AssistantMessage.user_id).where(AssistantMessage.thread_id == thread).limit(1)
        )
        if owner is not None and owner != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="chat not found")
    message_id = uuid.uuid4()
    # The job first (same transaction), so the message's job_id refers to a row.
    job_id = queue.enqueue(STAGE, {"message_id": str(message_id)}, session=db)
    db.flush()
    row = AssistantMessage(
        id=message_id,
        user_id=user.id,
        thread_id=thread,
        text=body.text.strip(),
        page=body.page,
        status=MessageStatus.PENDING,
        job_id=job_id,
    )
    db.add(row)
    db.flush()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="assistant_message",
        resource_id=row.id,
        details={"length": len(row.text), "page": row.page},
        request=request,
    )
    db.commit()
    db.refresh(row)
    return _out(db, user, row)


@router.get("/messages/{message_id}", response_model=MessageOut)
def get_message(
    message_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> MessageOut:
    row = db.scalar(
        select(AssistantMessage).where(
            AssistantMessage.id == message_id, AssistantMessage.user_id == user.id
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="message not found")
    if row.status != MessageStatus.PENDING:
        record(
            db,
            actor_id=user.id,
            action=AuditAction.READ,
            resource_type="assistant_message",
            resource_id=row.id,
            request=request,
        )
        db.commit()
    return _out(db, user, row)


@router.get("/messages", response_model=list[MessageOut])
def list_messages(
    user: CurrentUser,
    db: DbSession,
    request: Request,
    thread_id: uuid.UUID | None = None,
    limit: int = 30,
) -> list[MessageOut]:
    stmt = select(AssistantMessage).where(AssistantMessage.user_id == user.id)
    if thread_id is not None:
        stmt = stmt.where(AssistantMessage.thread_id == thread_id)
    rows = db.scalars(
        stmt.order_by(AssistantMessage.created_at.desc()).limit(max(1, min(limit, 100)))
    ).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="assistant_message",
        details={"count": len(rows), "thread_id": str(thread_id) if thread_id else None},
        request=request,
    )
    db.commit()
    return [_out(db, user, r) for r in reversed(rows)]


@router.get("/guide", response_model=list[GuideSectionOut])
def app_guide(user: CurrentUser) -> list[dict[str, Any]]:
    """The guide sections this person may read (admin pages for admins only)."""
    return [
        {"id": s.id, "title": s.title, "route": s.route, "who": s.who, "body": s.body}
        for s in guide.visible(user.role == Role.ADMIN)
    ]
