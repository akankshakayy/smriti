"""Action points API. Visibility in SQL (`actions.access`); every read and write
audited. Status is derived (assignees, deadline) unless explicitly closed."""

import uuid
from datetime import UTC, date, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import Select, and_, or_, select
from sqlalchemy.orm import Session

from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import accessible_conversation_ids
from smriti_backend.actions import deadlines as deadline_rules
from smriti_backend.actions import follow_up as follow_ups
from smriti_backend.actions.access import restrict_action_points, restrict_editable
from smriti_backend.actions.alerts import on_status_change
from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionStatus,
    AssigneeStatus,
    DeadlineSource,
    ProposalState,
    StatusProposal,
)
from smriti_backend.actions.service import Loaded, load, refresh_status
from smriti_backend.api.deps import DbSession, SessionFactory
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.guardrails.output import scrub_optional, scrub_text
from smriti_backend.summaries.speakers import neutral
from smriti_backend.telemetry import Event, EventType
from smriti_backend.telemetry.router import Telemetry

router = APIRouter(prefix="/action-points", tags=["action points"])


class AssigneeOut(BaseModel):
    id: uuid.UUID
    display_name: str
    user_id: uuid.UUID | None
    person_id: uuid.UUID | None
    speaker_label: str | None
    confirmed: bool
    status: AssigneeStatus
    evidence_segment_ids: list[str]


class DeadlineOut(BaseModel):
    id: uuid.UUID
    due_date: date | None
    stated_as: str | None
    quote: str | None
    # stated | smriti_set ("set by Smriti") | manual
    source: DeadlineSource
    reason: str | None
    evidence_segment_ids: list[str]
    # binding | pending | accepted | changed
    acceptance: Acceptance
    active: bool
    set_by: uuid.UUID | None
    accepted_by: uuid.UUID | None
    accepted_at: datetime | None
    created_at: datetime
    # For the label: "changed by …", "accepted by …".
    set_by_name: str | None = None
    accepted_by_name: str | None = None


class MentionOut(BaseModel):
    conversation_id: uuid.UUID
    kind: str
    segment_ids: list[str]


class ProposalOut(BaseModel):
    id: uuid.UUID
    assignee_id: uuid.UUID | None
    conversation_id: uuid.UUID
    proposed_status: AssigneeStatus
    # The meeting the evidence is from.
    conversation_title: str | None = None
    quote: str
    segment_ids: list[str]
    # pending | confirmed | rejected
    state: str
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    created_at: datetime


class ActionPointOut(BaseModel):
    id: uuid.UUID
    title: str
    description: str | None
    workspace_id: uuid.UUID | None
    origin_conversation_id: uuid.UUID
    origin_conversation_title: str | None = None
    evidence_segment_ids: list[str]
    status: ActionStatus
    assignees: list[AssigneeOut]
    deadline: DeadlineOut | None
    deadline_history: list[DeadlineOut]
    # Dependencies the caller may open (rule 4), and how many others there are: an
    # action point the caller cannot open is counted, never named.
    blocked_by: list[uuid.UUID]
    blocks: list[uuid.UUID]
    hidden_blocked_by: int = 0
    hidden_blocks: int = 0
    mentions: list[MentionOut]
    # Status changes proposed from later meetings; a person confirms or rejects each.
    proposals: list[ProposalOut] = []
    snapshot_id: uuid.UUID | None
    closed_by: uuid.UUID | None
    closed_at: datetime | None
    close_reason: str | None
    created_at: datetime
    # The caller may edit its title and close it (an editor of the origin meeting).
    can_edit: bool = False


def _deadline(d: object, names: dict[uuid.UUID, str]) -> DeadlineOut:
    out = DeadlineOut.model_validate(d, from_attributes=True)
    out.quote = scrub_optional(out.quote)
    out.set_by_name = names.get(out.set_by) if out.set_by else None
    out.accepted_by_name = names.get(out.accepted_by) if out.accepted_by else None
    return out


def _proposal(p: StatusProposal, titles: dict[uuid.UUID, str]) -> ProposalOut:
    out = ProposalOut.model_validate(p, from_attributes=True)
    out.quote = scrub_text(out.quote)[0]  # no PII leaves the app (6.4)
    out.conversation_title = titles.get(p.conversation_id)
    return out


def _labels(x: Loaded) -> tuple[dict[uuid.UUID, str], dict[uuid.UUID, str]]:
    """User names and meeting titles the output shows (one query each)."""
    from sqlalchemy.orm import object_session

    db = object_session(x.point)
    user_ids = {u for d in x.deadlines for u in (d.set_by, d.accepted_by) if u}
    meeting_ids = {x.point.origin_conversation_id, *(p.conversation_id for p in x.proposals)}
    names: dict[uuid.UUID, str] = {}
    titles: dict[uuid.UUID, str] = {}
    if db is not None and user_ids:
        names = {
            u.id: u.display_name or u.username
            for u in db.scalars(select(User).where(User.id.in_(user_ids)))
        }
    if db is not None:
        titles = {
            c.id: c.title
            for c in db.scalars(select(Conversation).where(Conversation.id.in_(meeting_ids)))
        }
    return names, titles


def to_out(x: Loaded) -> ActionPointOut:
    p = x.point
    names, titles = _labels(x)
    return ActionPointOut(
        id=p.id,
        # Generated text leaves the app without PII (plan 6.4).
        title=neutral(scrub_text(p.title)[0]),  # 10.67: never "Speaker N"
        description=scrub_optional(p.description),
        workspace_id=p.workspace_id,
        origin_conversation_id=p.origin_conversation_id,
        origin_conversation_title=titles.get(p.origin_conversation_id),
        evidence_segment_ids=p.evidence_segment_ids,
        status=x.status,
        assignees=[AssigneeOut.model_validate(a, from_attributes=True) for a in x.assignees],
        deadline=_deadline(x.deadline, names) if x.deadline else None,
        deadline_history=[_deadline(d, names) for d in x.deadlines],
        blocked_by=x.blocked_by,
        blocks=x.blocks,
        mentions=[MentionOut.model_validate(m, from_attributes=True) for m in x.mentions],
        proposals=[_proposal(pr, titles) for pr in x.proposals],
        snapshot_id=p.snapshot_id,
        closed_by=p.closed_by,
        closed_at=p.closed_at,
        close_reason=p.close_reason,
        created_at=p.created_at,
    )


def visible(db: DbSession, user: CurrentUser, point_id: uuid.UUID) -> ActionPoint:
    row = db.scalars(
        restrict_action_points(select(ActionPoint).where(ActionPoint.id == point_id), user)
    ).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="action point not found")
    return row


def action_point_outs(db: Session, user: User, points: list[ActionPoint]) -> list[ActionPointOut]:
    """The output rows, each saying whether the caller may edit it."""
    editable = set(
        db.scalars(
            restrict_editable(
                select(ActionPoint.id).where(ActionPoint.id.in_([p.id for p in points])), user
            )
        )
    )
    outs = [to_out(load(db, p)) for p in points]
    linked = {i for o in outs for i in (*o.blocked_by, *o.blocks)}
    seen = (
        set(
            db.scalars(
                restrict_action_points(
                    select(ActionPoint.id).where(ActionPoint.id.in_(linked)), user
                )
            )
        )
        if linked
        else set()
    )
    for o in outs:
        o.can_edit = o.id in editable
        o.hidden_blocked_by = sum(i not in seen for i in o.blocked_by)
        o.hidden_blocks = sum(i not in seen for i in o.blocks)
        o.blocked_by = [i for i in o.blocked_by if i in seen]
        o.blocks = [i for i in o.blocks if i in seen]
    return outs


def _audit(
    db: DbSession,
    user: CurrentUser,
    request: Request,
    action: AuditAction,
    point_id: object,
    **details: object,
) -> None:
    record(
        db,
        actor_id=user.id,
        action=action,
        resource_type="action_point",
        resource_id=point_id,
        details=details or None,
        request=request,
    )


@router.get("", response_model=list[ActionPointOut])
def list_action_points(
    user: CurrentUser,
    db: DbSession,
    request: Request,
    conversation_id: uuid.UUID | None = None,
    mine: bool = False,
    action_status: ActionStatus | None = None,
) -> list[ActionPointOut]:
    """Action points you can see, newest first; `mine`: only where you are an assignee."""
    stmt = restrict_action_points(select(ActionPoint), user).order_by(ActionPoint.created_at.desc())
    if conversation_id is not None:
        stmt = stmt.where(ActionPoint.origin_conversation_id == conversation_id)
    if mine:
        stmt = stmt.where(
            ActionPoint.id.in_(
                select(ActionPointAssignee.action_point_id).where(
                    ActionPointAssignee.user_id == user.id
                )
            )
        )
    outs = action_point_outs(db, user, list(db.scalars(stmt.limit(500))))
    if action_status is not None:
        outs = [o for o in outs if o.status == action_status]  # derived, e.g. overdue
    _audit(
        db,
        user,
        request,
        AuditAction.READ,
        None,
        list=True,
        count=len(outs),
        conversation_id=str(conversation_id) if conversation_id else None,
    )
    db.commit()
    return outs


class PendingProposalOut(ProposalOut):
    action_point_id: uuid.UUID
    action_point_title: str
    # The assignee it is about (None: the whole action point).
    assignee_name: str | None = None


def decidable_proposals(user: User) -> Select[tuple[StatusProposal, ActionPoint]]:
    """Pending proposals `user` may decide, as SQL (rule 4): on an action point they
    can see, and about them as an assignee (or about the whole action point while
    they are a confirmed assignee), or from or about a meeting they can edit."""
    editable = accessible_conversation_ids(user, AccessLevel.EDITOR)
    mine = select(ActionPointAssignee.id).where(
        ActionPointAssignee.user_id == user.id, ActionPointAssignee.confirmed.is_(True)
    )
    on_point_as_assignee = select(ActionPointAssignee.action_point_id).where(
        ActionPointAssignee.user_id == user.id, ActionPointAssignee.confirmed.is_(True)
    )
    return restrict_action_points(
        select(StatusProposal, ActionPoint)
        .join(ActionPoint, ActionPoint.id == StatusProposal.action_point_id)
        .where(
            StatusProposal.state == ProposalState.PENDING,
            or_(
                StatusProposal.assignee_id.in_(mine),
                and_(
                    StatusProposal.assignee_id.is_(None),
                    StatusProposal.action_point_id.in_(on_point_as_assignee),
                ),
                StatusProposal.conversation_id.in_(editable),
                ActionPoint.origin_conversation_id.in_(editable),
            ),
        )
        .order_by(StatusProposal.created_at),
        user,
    )


@router.get("/proposals", response_model=list[PendingProposalOut])
def my_pending_proposals(
    user: CurrentUser, db: DbSession, request: Request
) -> list[PendingProposalOut]:
    """Status changes proposed from later meetings that wait for my decision (14.6)."""
    outs = pending_proposal_outs(db, user)
    _audit(db, user, request, AuditAction.READ, None, proposals=True, count=len(outs))
    db.commit()
    return outs


def pending_proposal_outs(db: Session, user: User) -> list[PendingProposalOut]:
    """The proposals `user` may decide, as output rows (the caller audits)."""
    rows = db.execute(decidable_proposals(user).limit(200)).all()
    titles = dict(
        db.execute(
            select(Conversation.id, Conversation.title).where(
                Conversation.id.in_({p.conversation_id for p, _ in rows})
            )
        ).all()
    )
    names = dict(
        db.execute(
            select(ActionPointAssignee.id, ActionPointAssignee.display_name).where(
                ActionPointAssignee.id.in_({p.assignee_id for p, _ in rows if p.assignee_id})
            )
        ).all()
    )
    outs = [
        PendingProposalOut(
            **_proposal(p, titles).model_dump(),
            action_point_id=point.id,
            action_point_title=scrub_text(point.title)[0],
            assignee_name=names.get(p.assignee_id) if p.assignee_id else None,
        )
        for p, point in rows
    ]
    return outs


@router.get("/{point_id}", response_model=ActionPointOut)
def get_action_point(
    point_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> ActionPointOut:
    out = action_point_outs(db, user, [visible(db, user, point_id)])[0]
    _audit(db, user, request, AuditAction.READ, point_id)
    db.commit()
    return out


class AssigneeStatusIn(BaseModel):
    status: AssigneeStatus


@router.patch("/{point_id}/assignees/{assignee_id}", response_model=ActionPointOut)
def set_assignee_status(
    point_id: uuid.UUID,
    assignee_id: uuid.UUID,
    body: AssigneeStatusIn,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> ActionPointOut:
    """An assignee updates their own status; editors of the origin meeting may update
    anyone's. The action point is done only when every assignee is done."""
    point = visible(db, user, point_id)
    assignee = db.get(ActionPointAssignee, assignee_id)
    if assignee is None or assignee.action_point_id != point.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="assignee not found")
    editor = (
        db.scalars(
            restrict_editable(select(ActionPoint.id).where(ActionPoint.id == point.id), user)
        ).first()
        is not None
    )
    if assignee.user_id != user.id and not editor:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="only the assignee or an editor")
    if not assignee.confirmed:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="unconfirmed speaker: confirm the speaker's name before this assignment moves",
        )
    before = assignee.status
    assignee.status = body.status
    refresh_status(db, point)
    _audit(
        db,
        user,
        request,
        AuditAction.EDIT,
        point.id,
        assignee_id=str(assignee.id),
        status={"from": before.value, "to": body.status.value},
    )
    db.commit()
    return action_point_outs(db, user, [point])[0]


class CloseIn(BaseModel):
    status: Literal["done", "dropped"]
    reason: str = Field(min_length=3, max_length=2000)


class TitleIn(BaseModel):
    title: str = Field(min_length=1, max_length=500)


@router.patch("/{point_id}", response_model=ActionPointOut)
def edit_action_point(
    point_id: uuid.UUID,
    body: TitleIn,
    user: CurrentUser,
    db: DbSession,
    request: Request,
    telemetry: Telemetry,
) -> ActionPointOut:
    """Correct the title in place (plan 14.3). Editors of the origin meeting only;
    audited (lengths only), with telemetry carrying before/after for edit distance."""
    visible(db, user, point_id)
    point = db.scalars(
        restrict_editable(select(ActionPoint).where(ActionPoint.id == point_id), user)
    ).first()
    if point is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="editor access to the meeting needed")
    new = scrub_text(body.title.strip())[0]
    if not new:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="title is empty")
    old = point.title
    if new != old:
        point.title = new
        _audit(
            db,
            user,
            request,
            AuditAction.EDIT,
            point.id,
            field="title",
            before_chars=len(old),
            after_chars=len(new),
        )
        db.commit()
        telemetry.emit(
            Event(
                EventType.ACTION_POINT_EDITED,
                user.id,
                conversation_id=point.origin_conversation_id,
                resource_type="action_point",
                resource_id=str(point.id),
                before=old,
                after=new,
                properties={"field": "title"},
            )
        )
    return action_point_outs(db, user, [point])[0]


@router.post("/{point_id}/close", response_model=ActionPointOut)
def close_action_point(
    point_id: uuid.UUID, body: CloseIn, user: CurrentUser, db: DbSession, request: Request
) -> ActionPointOut:
    """Close it explicitly (done or dropped), whatever the assignees' statuses.
    Editors of the origin meeting only."""
    visible(db, user, point_id)
    point = db.scalars(
        restrict_editable(select(ActionPoint).where(ActionPoint.id == point_id), user)
    ).first()
    if point is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="editor access to the meeting needed")
    old, point.status = point.status, ActionStatus(body.status)
    point.closed_by, point.closed_at, point.close_reason = user.id, datetime.now(UTC), body.reason
    on_status_change(db, point, old, point.status)  # dependency alerts (10.8)
    _audit(db, user, request, AuditAction.EDIT, point.id, closed=body.status, reason=body.reason)
    db.commit()
    return action_point_outs(db, user, [point])[0]


def _assignee_of(db: DbSession, point: ActionPoint, user: CurrentUser) -> bool:
    return (
        db.scalars(
            select(ActionPointAssignee.id).where(
                ActionPointAssignee.action_point_id == point.id,
                ActionPointAssignee.user_id == user.id,
                ActionPointAssignee.confirmed.is_(True),
            )
        ).first()
        is not None
    )


@router.post("/{point_id}/deadline/accept", response_model=ActionPointOut)
def accept_deadline(
    point_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> ActionPointOut:
    """An assignee accepts the deadline Smriti set; from then on it is binding."""
    point = visible(db, user, point_id)
    if not _assignee_of(db, point, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="only an assignee can accept")
    try:
        row = deadline_rules.accept(db, point, user)
    except deadline_rules.DeadlineError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    refresh_status(db, point)
    _audit(
        db,
        user,
        request,
        AuditAction.EDIT,
        point.id,
        deadline_id=str(row.id),
        deadline="accepted",
        due_date=str(row.due_date),
    )
    db.commit()
    return action_point_outs(db, user, [point])[0]


class DeadlineIn(BaseModel):
    due_date: date
    reason: str | None = Field(default=None, max_length=2000)


@router.put("/{point_id}/deadline", response_model=ActionPointOut)
def change_deadline(
    point_id: uuid.UUID, body: DeadlineIn, user: CurrentUser, db: DbSession, request: Request
) -> ActionPointOut:
    """An assignee sets another deadline. The old one stays in the history as
    `changed`; the new one is theirs (manual, accepted)."""
    point = visible(db, user, point_id)
    if not _assignee_of(db, point, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="only an assignee can change it")
    before = deadline_rules.active_deadline(db, point)
    row = deadline_rules.change(db, point, user, body.due_date, body.reason)
    refresh_status(db, point)
    _audit(
        db,
        user,
        request,
        AuditAction.EDIT,
        point.id,
        deadline="changed",
        due_date={"from": str(before.due_date) if before else None, "to": str(row.due_date)},
        source={"from": before.source.value if before else None, "to": row.source.value},
        reason=body.reason,
    )
    db.commit()
    return action_point_outs(db, user, [point])[0]


class ProposalDecisionIn(BaseModel):
    decision: Literal["confirm", "reject"]


def _may_decide(
    db: DbSession, user: CurrentUser, point: ActionPoint, proposal: StatusProposal
) -> bool:
    """The assignee it is about (or, if about the whole action point, any confirmed
    assignee), or an editor of the meeting it came from or of the origin meeting."""
    if proposal.assignee_id is not None:
        assignee = db.get(ActionPointAssignee, proposal.assignee_id)
        if assignee is not None and assignee.user_id == user.id:
            return True
    elif _assignee_of(db, point, user):
        return True
    editable = accessible_conversation_ids(user, AccessLevel.EDITOR)
    return (
        db.scalars(
            select(Conversation.id).where(
                Conversation.id.in_([proposal.conversation_id, point.origin_conversation_id]),
                Conversation.id.in_(editable),
            )
        ).first()
        is not None
    )


@router.post("/proposals/{proposal_id}/decision", response_model=ActionPointOut)
def decide_proposal(
    proposal_id: uuid.UUID,
    body: ProposalDecisionIn,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> ActionPointOut:
    """Confirm (the status changes now) or reject a status proposed from a later
    meeting. Nothing changes status without this."""
    proposal = db.get(StatusProposal, proposal_id)
    if proposal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="proposal not found")
    point = visible(db, user, proposal.action_point_id)
    if not _may_decide(db, user, point, proposal):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="only the assignee or an editor")
    try:
        follow_ups.decide(db, proposal, user, body.decision == "confirm")
    except follow_ups.DecisionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    _audit(
        db,
        user,
        request,
        AuditAction.EDIT,
        point.id,
        proposal_id=str(proposal.id),
        proposal=body.decision,
        proposed_status=proposal.proposed_status.value,
        from_meeting=str(proposal.conversation_id),
    )
    db.commit()
    return action_point_outs(db, user, [point])[0]


class CreateIn(BaseModel):
    conversation_id: uuid.UUID
    title: str = Field(min_length=3, max_length=500)
    assignee_user_id: uuid.UUID | None = None
    due_date: date | None = None


@router.post("", response_model=ActionPointOut, status_code=status.HTTP_201_CREATED)
def create_action_point(
    body: CreateIn, user: CurrentUser, db: DbSession, factory: SessionFactory, request: Request
) -> ActionPointOut:
    """Add an action point by hand to a meeting you can edit (plan 11.8): you are its
    source, so it cites nothing; the assignee is the person you pick; a deadline you set
    is `manual`, binding once the assignee has it as theirs (`actions.manual`)."""
    from smriti_backend.access.dependencies import require_conversation_access
    from smriti_backend.actions.manual import create_manual

    conversation = require_conversation_access(AccessLevel.EDITOR, AuditAction.EDIT)(
        conversation_id=body.conversation_id, user=user, db=db, factory=factory, request=request
    )
    try:
        point = create_manual(
            db,
            user,
            conversation,
            title=body.title,
            assignee_user_id=body.assignee_user_id,
            due=body.due_date,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    db.commit()
    return action_point_outs(db, user, [point])[0]
