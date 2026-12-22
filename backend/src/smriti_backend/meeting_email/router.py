"""Daily meeting e-mail API (plan 18.6). Every call is audited; addresses never go
into the audit log (ids and counts only).

- `GET/POST /me/email-recipients`, `PATCH/DELETE /me/email-recipients/{id}`: my list.
- `GET /me/meeting-emails`: meetings asking for my decision, tonight's meetings and
  whether I still have to say how they are grouped.
- `PUT /me/meeting-emails/grouping`: tonight's e-mails (one, one per meeting, or mine).
- `GET/PUT /conversations/{id}/email`: one meeting (the owner decides).
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from smriti_backend.access.dependencies import ViewableConversation
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import get_job_queue
from smriti_backend.meeting_email import service
from smriti_backend.meeting_email.models import EmailRecipient, MeetingEmail, MeetingEmailState
from smriti_backend.settings import get_settings

router = APIRouter(tags=["meeting-email"])


def _fail(exc: service.MeetingEmailError) -> HTTPException:
    return HTTPException(exc.status, detail=str(exc))


# --- recipients ---------------------------------------------------------------------


class RecipientIn(BaseModel):
    address: str = Field(min_length=3, max_length=254)
    name: str | None = Field(default=None, max_length=120)


class RecipientPatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    active: bool | None = None


class RecipientOut(BaseModel):
    id: uuid.UUID
    address: str
    name: str | None
    active: bool


def _out(r: EmailRecipient) -> RecipientOut:
    return RecipientOut(id=r.id, address=r.address, name=r.name, active=r.active)


@router.get("/me/email-recipients", response_model=list[RecipientOut])
def list_recipients(user: CurrentUser, db: DbSession, request: Request) -> list[RecipientOut]:
    rows = service.recipients_of(db, user.id)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="email_recipient",
        details={"count": len(rows)},
        request=request,
    )
    db.commit()
    return [_out(r) for r in rows]


@router.post("/me/email-recipients", response_model=RecipientOut, status_code=201)
def add_recipient(
    body: RecipientIn, user: CurrentUser, db: DbSession, request: Request
) -> RecipientOut:
    try:
        address = service.check_address(db, user, get_settings(), body.address)
    except service.MeetingEmailError as exc:
        raise _fail(exc) from exc
    if any(r.address.lower() == address.lower() for r in service.recipients_of(db, user.id)):
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="That address is already on your list."
        )
    row = EmailRecipient(user_id=user.id, address=address, name=(body.name or "").strip() or None)
    db.add(row)
    db.flush()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="email_recipient",
        resource_id=row.id,
        request=request,
    )
    db.commit()
    return _out(row)


def _own(db: DbSession, user_id: uuid.UUID, recipient_id: uuid.UUID) -> EmailRecipient:
    row = db.get(EmailRecipient, recipient_id)
    if row is None or row.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="recipient not found")
    return row


@router.patch("/me/email-recipients/{recipient_id}", response_model=RecipientOut)
def edit_recipient(
    recipient_id: uuid.UUID,
    body: RecipientPatch,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> RecipientOut:
    row = _own(db, user.id, recipient_id)
    if body.name is not None:
        row.name = body.name.strip() or None
    if body.active is not None:
        row.active = body.active
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="email_recipient",
        resource_id=row.id,
        details={"active": row.active},
        request=request,
    )
    db.commit()
    return _out(row)


@router.delete("/me/email-recipients/{recipient_id}", status_code=204)
def remove_recipient(
    recipient_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> None:
    row = _own(db, user.id, recipient_id)
    db.delete(row)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.DELETE,
        resource_type="email_recipient",
        resource_id=recipient_id,
        request=request,
    )
    db.commit()


# --- my meetings ------------------------------------------------------------------


class MeetingEmailOut(BaseModel):
    conversation_id: uuid.UUID
    title: str
    state: MeetingEmailState
    recipient_ids: list[uuid.UUID]
    group_no: int | None
    asked_at: datetime
    decided_at: datetime | None
    sent_at: datetime | None


class OverviewOut(BaseModel):
    enabled: bool
    # A mail server is set; otherwise approved meetings wait.
    mail_ready: bool
    send_time: str
    next_send_at: datetime
    asked: list[MeetingEmailOut]
    tonight: list[MeetingEmailOut]
    # Two or more meetings wait and I have not said how to group them: nothing is
    # sent until I do.
    needs_grouping: bool
    recipients: list[RecipientOut]


def _titles(db: DbSession, user: CurrentUser, ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    stmt = select(Conversation.id, Conversation.title).where(Conversation.id.in_(ids))
    return {
        cid: title for cid, title in db.execute(restrict_to_accessible(stmt, user, Conversation.id))
    }


def _meeting_out(row: MeetingEmail, title: str) -> MeetingEmailOut:
    return MeetingEmailOut(
        conversation_id=row.conversation_id,
        title=title,
        state=row.state,
        recipient_ids=[uuid.UUID(i) for i in row.recipient_ids],
        group_no=row.group_no,
        asked_at=row.asked_at,
        decided_at=row.decided_at,
        sent_at=row.sent_at,
    )


@router.get("/me/meeting-emails", response_model=OverviewOut)
def overview(user: CurrentUser, db: DbSession, request: Request) -> OverviewOut:
    settings = get_settings()
    asked = list(
        db.scalars(
            select(MeetingEmail)
            .where(
                MeetingEmail.user_id == user.id,
                MeetingEmail.state == MeetingEmailState.ASKED,
            )
            .order_by(MeetingEmail.asked_at.desc())
            .limit(100)
        )
    )
    tonight = service.waiting(db, user.id)
    titles = _titles(db, user, [r.conversation_id for r in (*asked, *tonight)])
    out = OverviewOut(
        enabled=settings.meeting_email_enabled,
        mail_ready=settings.smtp_configured,
        send_time=settings.meeting_email_time,
        next_send_at=service.next_send_at(settings),
        asked=[
            _meeting_out(r, titles[r.conversation_id]) for r in asked if r.conversation_id in titles
        ],
        tonight=[
            _meeting_out(r, titles[r.conversation_id])
            for r in tonight
            if r.conversation_id in titles
        ],
        needs_grouping=service.needs_grouping(tonight),
        recipients=[_out(r) for r in service.recipients_of(db, user.id)],
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="meeting_email",
        details={"asked": len(out.asked), "tonight": len(out.tonight)},
        request=request,
    )
    db.commit()
    return out


class GroupingIn(BaseModel):
    # Each inner list is one e-mail.
    groups: list[list[uuid.UUID]] = Field(min_length=1, max_length=100)


@router.put("/me/meeting-emails/grouping", response_model=OverviewOut)
def set_grouping(
    body: GroupingIn, user: CurrentUser, db: DbSession, request: Request
) -> OverviewOut:
    settings = get_settings()
    try:
        rows = service.set_grouping(db, user, body.groups)
    except service.MeetingEmailError as exc:
        raise _fail(exc) from exc
    # Tonight's sending time has passed: send now instead of tomorrow.
    late = service.send_now_if_late(db, get_job_queue(), user, settings)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="meeting_email",
        details={
            "grouping": [len(g) for g in body.groups],
            "meetings": len(rows),
            "send_now": late,
        },
        request=request,
    )
    db.commit()
    return overview(user, db, request)


# --- one meeting -----------------------------------------------------------------


class ConversationEmailOut(BaseModel):
    enabled: bool
    can_decide: bool
    state: MeetingEmailState | None
    recipient_ids: list[uuid.UUID]
    sent_at: datetime | None
    next_send_at: datetime
    recipients: list[RecipientOut]
    # This approval came after today's sending time: it is being sent right away.
    sending_now: bool = False


class ConversationEmailIn(BaseModel):
    send: bool
    # From my list; omitted = everyone active on it.
    recipient_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)


def _conversation_out(
    db: DbSession, user: CurrentUser, conversation: Conversation
) -> ConversationEmailOut:
    settings = get_settings()
    row = db.scalars(
        select(MeetingEmail).where(MeetingEmail.conversation_id == conversation.id)
    ).first()
    owner = conversation.owner_id == user.id
    return ConversationEmailOut(
        enabled=settings.meeting_email_enabled,
        can_decide=owner,
        state=row.state if row and owner else None,
        recipient_ids=[uuid.UUID(i) for i in row.recipient_ids] if row and owner else [],
        sent_at=row.sent_at if row and owner else None,
        next_send_at=service.next_send_at(settings),
        recipients=[_out(r) for r in service.recipients_of(db, user.id)] if owner else [],
    )


@router.get("/conversations/{conversation_id}/email", response_model=ConversationEmailOut)
def conversation_email(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> ConversationEmailOut:
    out = _conversation_out(db, user, conversation)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="meeting_email",
        resource_id=conversation.id,
        request=request,
    )
    db.commit()
    return out


@router.put("/conversations/{conversation_id}/email", response_model=ConversationEmailOut)
def decide_conversation_email(
    body: ConversationEmailIn,
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    factory: SessionFactory,
    request: Request,
) -> ConversationEmailOut:
    if not get_settings().meeting_email_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Meeting e-mails are turned off.")
    try:
        row = service.decide(db, conversation, user, body.send, body.recipient_ids)
    except service.MeetingEmailError as exc:
        if exc.status == 403:
            record_now(
                factory,
                actor_id=user.id,
                action=AuditAction.EDIT,
                resource_type="meeting_email",
                resource_id=conversation.id,
                outcome=AuditOutcome.DENIED,
                details={"reason": "not_owner"},
                request=request,
            )
        raise _fail(exc) from exc
    late = body.send and service.send_now_if_late(db, get_job_queue(), user, get_settings())
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="meeting_email",
        resource_id=conversation.id,
        details={"send": body.send, "recipient_ids": row.recipient_ids, "send_now": late},
        request=request,
    )
    db.commit()
    return _conversation_out(db, user, conversation).model_copy(update={"sending_now": late})
