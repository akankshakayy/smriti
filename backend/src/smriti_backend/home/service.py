"""What My Smriti shows one user (plan 14.8). Facts only: no scores, no rankings of
people.

Permissions are SQL conditions on every query (rule 4): action points through
`actions.access.restrict_action_points`, meetings through `restrict_to_accessible`,
proposals through `actions.router.decidable_proposals`; tool approvals,
notifications and preferences are the user's own rows. The page sorts what those
queries return into sections; it never filters for permissions afterwards.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import Select, String, cast, distinct, func, or_, select
from sqlalchemy.orm import Session

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.actions.access import restrict_action_points
from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDependency,
    ActionStatus,
    AssigneeStatus,
    DeadlineSource,
)
from smriti_backend.actions.router import (
    ActionPointOut,
    PendingProposalOut,
    action_point_outs,
    pending_proposal_outs,
)
from smriti_backend.actions.service import load
from smriti_backend.actions.status import local_today
from smriti_backend.agent.models import ApprovalStatus, ToolApproval
from smriti_backend.auth.models import User
from smriti_backend.conversations.deletion import KIND as DELETION_KIND
from smriti_backend.conversations.models import Conversation, MeetingType, SpeakerName
from smriti_backend.conversations.router import _has_summary
from smriti_backend.governance.models import ApprovalRequest, RequestStatus
from smriti_backend.guardrails.output import scrub_text
from smriti_backend.notifications.kinds import shown
from smriti_backend.notifications.models import Notification
from smriti_backend.pipeline.status import PipelineState, pipeline_states

CLOSED = (ActionStatus.DONE, ActionStatus.DROPPED)
BINDING = (Acceptance.BINDING, Acceptance.ACCEPTED)
# Notices the owner of a meeting must see (deletion requests come from their own rows).
NOTICE_KINDS = ("break_glass_started",)
MAX_POINTS = 500
MAX_MEETINGS = 8
# The Ask box's "my work" scope: the newest meetings, at most this many.
MAX_SCOPE_MEETINGS = 500


# --- output -----------------------------------------------------------------------


class PointRef(BaseModel):
    id: uuid.UUID
    title: str
    status: ActionStatus
    origin_conversation_id: uuid.UUID
    origin_conversation_title: str | None = None


class WaitingOn(BaseModel):
    """The other side of a dependency. `visible` False: an action point the user
    cannot open: nothing about it is shown."""

    visible: bool
    point: PointRef | None = None
    # Who it rests on: display names as recorded ("unconfirmed (Speaker 2)" stays so).
    assignees: list[str] = []


class BlockerOut(BaseModel):
    point: PointRef
    waiting_on: WaitingOn | None
    # When the dependency was recorded, or when the status was set to blocked.
    since: datetime
    # "dependency": a recorded blocked-by link; "status": marked blocked, no link.
    kind: str


class MyDay(BaseModel):
    today: date
    week_ends: date
    due_today: list[ActionPointOut]
    due_this_week: list[ActionPointOut]
    overdue: list[ActionPointOut]
    awaiting_acceptance: list[ActionPointOut]


class MyBlockers(BaseModel):
    blocking_me: list[BlockerOut]
    waiting_on_me: list[BlockerOut]


class SpeakersToConfirm(BaseModel):
    conversation_id: uuid.UUID
    conversation_title: str
    speaker_labels: list[str]
    action_point_count: int


class ApprovalBrief(BaseModel):
    id: uuid.UUID
    tool_name: str
    risk: str
    created_at: datetime


class NoticeOut(BaseModel):
    # break_glass_started | deletion_pending
    kind: str
    conversation_id: uuid.UUID | None
    conversation_title: str | None
    created_at: datetime
    notification_id: uuid.UUID | None = None
    details: dict[str, object] = {}


class ToConfirm(BaseModel):
    speakers: list[SpeakersToConfirm]
    proposals: list[PendingProposalOut]
    approvals: list[ApprovalBrief]
    notices: list[NoticeOut]

    @property
    def count(self) -> int:
        return (
            sum(len(s.speaker_labels) for s in self.speakers)
            + len(self.proposals)
            + len(self.approvals)
            + len(self.notices)
        )


class MeetingOut(BaseModel):
    id: uuid.UUID
    title: str
    meeting_type: MeetingType
    created_at: datetime
    # owner | attended (a speaker whose confirmed name is mine)
    role: str
    pipeline_state: PipelineState
    # ready | processing | failed | not_yet
    summary_status: str
    my_action_points: list[PointRef]


class Counts(BaseModel):
    """The sidebar's numbers (14.12). Numbers only."""

    overdue: int
    to_confirm: int
    # Smriti-set deadlines on my action points that wait for my acceptance.
    awaiting_acceptance: int = 0
    # Inbox: tool approvals and status proposals I may decide, unread notifications.
    inbox: int = 0


class HomeOut(BaseModel):
    my_day: MyDay
    blockers: MyBlockers
    to_confirm: ToConfirm
    meetings: list[MeetingOut]
    commitments: list[ActionPointOut]
    counts: Counts


# --- queries ----------------------------------------------------------------------


def _my_names(user: User) -> list[str]:
    return sorted({n.casefold() for n in (user.display_name, user.username) if n})


def attended_ids(user: User) -> Select[tuple[uuid.UUID]]:
    """Meetings where a speaker's confirmed name is mine (rule 3: names are only ever
    set by a person). Not a permission: callers still restrict to accessible ones."""
    return select(SpeakerName.conversation_id).where(
        func.lower(SpeakerName.display_name).in_(_my_names(user))
    )


def my_point_ids(user: User) -> Select[tuple[uuid.UUID]]:
    """Action points where I am a confirmed assignee."""
    return select(ActionPointAssignee.action_point_id).where(
        ActionPointAssignee.user_id == user.id, ActionPointAssignee.confirmed.is_(True)
    )


def my_meeting_ids(db: Session, user: User) -> list[uuid.UUID]:
    """The Ask box's "my work" scope: meetings I can open that I own, attended as a
    confirmed speaker, or that my action points come from (newest first)."""
    origins = restrict_action_points(
        select(ActionPoint.origin_conversation_id).where(ActionPoint.id.in_(my_point_ids(user))),
        user,
    )
    stmt = (
        select(Conversation.id)
        .where(
            or_(
                Conversation.owner_id == user.id,
                Conversation.id.in_(attended_ids(user)),
                Conversation.id.in_(origins),
            )
        )
        .order_by(Conversation.created_at.desc())
        .limit(MAX_SCOPE_MEETINGS)
    )
    return list(db.scalars(restrict_to_accessible(stmt, user, Conversation.id)))


def _ref(o: ActionPointOut) -> PointRef:
    return PointRef(
        id=o.id,
        title=o.title,
        status=o.status,
        origin_conversation_id=o.origin_conversation_id,
        origin_conversation_title=o.origin_conversation_title,
    )


def _mine(o: ActionPointOut, user: User) -> list[object]:
    return [a for a in o.assignees if a.user_id == user.id and a.confirmed]


def _my_part_open(o: ActionPointOut, user: User) -> bool:
    """Not closed, and my own part not done."""
    return o.status not in CLOSED and any(a.status != AssigneeStatus.DONE for a in _mine(o, user))


def week_end(today: date) -> date:
    """The Sunday ending this week (today itself on a Sunday)."""
    return today + timedelta(days=6 - today.weekday())


def my_day(outs: list[ActionPointOut], user: User, today: date) -> MyDay:
    end = week_end(today)
    day = MyDay(
        today=today,
        week_ends=end,
        due_today=[],
        due_this_week=[],
        overdue=[],
        awaiting_acceptance=[],
    )
    for o in outs:
        if not _my_part_open(o, user):
            continue
        d = o.deadline
        if o.status == ActionStatus.OVERDUE:
            day.overdue.append(o)
        elif d and d.due_date and d.acceptance in BINDING:
            # Only binding or accepted deadlines make anything due (rule 3).
            if d.due_date == today:
                day.due_today.append(o)
            elif today < d.due_date <= end:
                day.due_this_week.append(o)
        if d and d.source == DeadlineSource.SMRITI_SET and d.acceptance == Acceptance.PENDING:
            day.awaiting_acceptance.append(o)
    by_due = lambda o: o.deadline.due_date if o.deadline and o.deadline.due_date else date.max  # noqa: E731
    for items in (day.due_this_week, day.overdue, day.awaiting_acceptance):
        items.sort(key=by_due)
    return day


@dataclass
class _Visible:
    refs: dict[uuid.UUID, PointRef] = field(default_factory=dict)
    assignees: dict[uuid.UUID, list[str]] = field(default_factory=dict)


def _visible_points(db: Session, user: User, ids: set[uuid.UUID]) -> _Visible:
    """The given action points that `user` may see, with their assignees' names."""
    out = _Visible()
    if not ids:
        return out
    points = list(
        db.scalars(restrict_action_points(select(ActionPoint).where(ActionPoint.id.in_(ids)), user))
    )
    titles = dict(
        db.execute(
            select(Conversation.id, Conversation.title).where(
                Conversation.id.in_({p.origin_conversation_id for p in points})
            )
        ).all()
    )
    for p in points:
        loaded = load(db, p)
        out.refs[p.id] = PointRef(
            id=p.id,
            title=scrub_text(p.title)[0],
            status=loaded.status,
            origin_conversation_id=p.origin_conversation_id,
            origin_conversation_title=titles.get(p.origin_conversation_id),
        )
        out.assignees[p.id] = [a.display_name for a in loaded.assignees]
    return out


def blockers(db: Session, user: User, outs: list[ActionPointOut]) -> MyBlockers:
    open_mine = {o.id: o for o in outs if _my_part_open(o, user)}
    result = MyBlockers(blocking_me=[], waiting_on_me=[])
    if not open_mine:
        return result
    ids = list(open_mine)
    upstream = list(
        db.scalars(
            select(ActionPointDependency).where(ActionPointDependency.action_point_id.in_(ids))
        )
    )
    downstream = list(
        db.scalars(
            select(ActionPointDependency).where(
                ActionPointDependency.blocked_by_id.in_(ids),
                # "Of others": not action points I am an assignee of myself.
                ActionPointDependency.action_point_id.not_in(my_point_ids(user)),
            )
        )
    )
    seen = _visible_points(
        db,
        user,
        {d.blocked_by_id for d in upstream} | {d.action_point_id for d in downstream},
    )
    linked: set[uuid.UUID] = set()
    for dep in sorted(upstream, key=lambda d: d.created_at):
        ref = seen.refs.get(dep.blocked_by_id)
        if ref is not None and ref.status in CLOSED:
            continue  # resolved: nothing to wait on any more
        linked.add(dep.action_point_id)
        result.blocking_me.append(
            BlockerOut(
                point=_ref(open_mine[dep.action_point_id]),
                waiting_on=WaitingOn(
                    visible=ref is not None,
                    point=ref,
                    assignees=seen.assignees.get(dep.blocked_by_id, []),
                ),
                since=dep.created_at,
                kind="dependency",
            )
        )
    # Marked blocked by me without a recorded link: say so, with since when.
    rows = db.execute(
        select(ActionPointAssignee.action_point_id, ActionPointAssignee.updated_at).where(
            ActionPointAssignee.action_point_id.in_(ids),
            ActionPointAssignee.user_id == user.id,
            ActionPointAssignee.status == AssigneeStatus.BLOCKED,
        )
    ).all()
    for point_id, since in rows:
        if point_id not in linked:
            result.blocking_me.append(
                BlockerOut(
                    point=_ref(open_mine[point_id]), waiting_on=None, since=since, kind="status"
                )
            )
    for dep in sorted(downstream, key=lambda d: d.created_at):
        ref = seen.refs.get(dep.action_point_id)
        if ref is None or ref.status in CLOSED:
            continue  # others' work I cannot see stays out entirely
        result.waiting_on_me.append(
            BlockerOut(
                point=ref,
                waiting_on=WaitingOn(
                    visible=True,
                    point=_ref(open_mine[dep.blocked_by_id]),
                    assignees=[user.display_name or user.username],
                ),
                since=dep.created_at,
                kind="dependency",
            )
        )
    return result


def speakers_to_confirm(db: Session, user: User) -> list[SpeakersToConfirm]:
    """Speaker labels in meetings I own that open action points wait on (no confirmed
    name yet), so they can be assigned (plan 10.4)."""
    named = select(SpeakerName.speaker_label).where(
        SpeakerName.conversation_id == ActionPoint.origin_conversation_id,
        SpeakerName.speaker_label == ActionPointAssignee.speaker_label,
    )
    stmt = (
        select(
            ActionPoint.origin_conversation_id,
            Conversation.title,
            ActionPointAssignee.speaker_label,
            func.count(distinct(ActionPoint.id)),
        )
        .join(ActionPoint, ActionPoint.id == ActionPointAssignee.action_point_id)
        .join(Conversation, Conversation.id == ActionPoint.origin_conversation_id)
        .where(
            Conversation.owner_id == user.id,
            ActionPointAssignee.confirmed.is_(False),
            ActionPointAssignee.speaker_label.is_not(None),
            ActionPoint.closed_at.is_(None),
            ~named.exists(),
        )
        .group_by(ActionPoint.origin_conversation_id, Conversation.title)
        .group_by(ActionPointAssignee.speaker_label)
    )
    rows = db.execute(restrict_to_accessible(stmt, user, ActionPoint.origin_conversation_id)).all()
    grouped: dict[uuid.UUID, SpeakersToConfirm] = {}
    for cid, title, label, count in rows:
        item = grouped.setdefault(
            cid,
            SpeakersToConfirm(
                conversation_id=cid,
                conversation_title=title,
                speaker_labels=[],
                action_point_count=0,
            ),
        )
        item.speaker_labels.append(label)
        item.action_point_count += count
    for item in grouped.values():
        item.speaker_labels.sort()
    return sorted(grouped.values(), key=lambda s: s.conversation_title)


def notices(db: Session, user: User) -> list[NoticeOut]:
    """Unread break-glass notices about my meetings, and deletion requests of my
    meetings that wait for an admin's approval."""
    out: list[NoticeOut] = []
    owned = select(Conversation.id).where(Conversation.owner_id == user.id)
    notes = list(
        db.scalars(
            select(Notification)
            .where(
                Notification.user_id == user.id,
                Notification.kind.in_(NOTICE_KINDS),
                Notification.read_at.is_(None),
            )
            .order_by(Notification.created_at.desc())
            .limit(50)
        )
    )
    pending = list(
        db.scalars(
            select(ApprovalRequest).where(
                ApprovalRequest.kind == DELETION_KIND,
                ApprovalRequest.status == RequestStatus.PENDING,
                ApprovalRequest.payload["conversation_id"].astext.in_(
                    select(cast(Conversation.id, String)).where(Conversation.owner_id == user.id)
                ),
            )
        )
    )
    meeting_ids = {n.conversation_id for n in notes if n.conversation_id} | {
        uuid.UUID(r.payload["conversation_id"]) for r in pending
    }
    titles = dict(
        db.execute(
            restrict_to_accessible(
                select(Conversation.id, Conversation.title).where(
                    Conversation.id.in_(meeting_ids), Conversation.id.in_(owned)
                ),
                user,
                Conversation.id,
            )
        ).all()
    )
    for n in notes:
        payload = n.payload or {}
        out.append(
            NoticeOut(
                kind=n.kind,
                conversation_id=n.conversation_id,
                conversation_title=titles.get(n.conversation_id) if n.conversation_id else None,
                created_at=n.created_at,
                notification_id=n.id,
                details={
                    k: payload[k]
                    for k in ("admin_username", "reason", "expires_at")
                    if k in payload
                },
            )
        )
    for r in pending:
        cid = uuid.UUID(r.payload["conversation_id"])
        out.append(
            NoticeOut(
                kind="deletion_pending",
                conversation_id=cid,
                conversation_title=titles.get(cid),
                created_at=r.created_at,
            )
        )
    return sorted(out, key=lambda n: n.created_at, reverse=True)


def to_confirm(db: Session, user: User) -> ToConfirm:
    approvals = db.scalars(
        select(ToolApproval)
        .where(
            ToolApproval.requested_for == user.id,
            ToolApproval.status == ApprovalStatus.PENDING,
        )
        .order_by(ToolApproval.created_at)
        .limit(100)
    )
    return ToConfirm(
        speakers=speakers_to_confirm(db, user),
        proposals=pending_proposal_outs(db, user),
        approvals=[
            ApprovalBrief(id=a.id, tool_name=a.tool_name, risk=a.risk, created_at=a.created_at)
            for a in approvals
        ],
        notices=notices(db, user),
    )


def _summary_status(has_summary: bool, state: PipelineState) -> str:
    if has_summary:
        return "ready"
    if state == PipelineState.RUNNING:
        return "processing"
    if state == PipelineState.FAILED:
        return "failed"
    return "not_yet"


def meetings(db: Session, user: User, outs: list[ActionPointOut]) -> list[MeetingOut]:
    stmt = (
        select(Conversation, _has_summary())
        .where(or_(Conversation.owner_id == user.id, Conversation.id.in_(attended_ids(user))))
        .order_by(Conversation.created_at.desc())
        .limit(MAX_MEETINGS)
    )
    rows = db.execute(restrict_to_accessible(stmt, user, Conversation.id)).all()
    states = pipeline_states(db, user, [c for c, _ in rows])
    by_origin: dict[uuid.UUID, list[PointRef]] = defaultdict(list)
    for o in outs:
        by_origin[o.origin_conversation_id].append(_ref(o))
    return [
        MeetingOut(
            id=c.id,
            title=c.title,
            meeting_type=c.meeting_type,
            created_at=c.created_at,
            role="owner" if c.owner_id == user.id else "attended",
            pipeline_state=states[c.id],
            summary_status=_summary_status(bool(has_summary), states[c.id]),
            my_action_points=by_origin.get(c.id, []),
        )
        for c, has_summary in rows
    ]


def my_action_points(db: Session, user: User) -> list[ActionPointOut]:
    """Everything assigned to me (confirmed), across meetings, newest first."""
    stmt = (
        restrict_action_points(select(ActionPoint), user)
        .where(ActionPoint.id.in_(my_point_ids(user)))
        .order_by(ActionPoint.created_at.desc())
        .limit(MAX_POINTS)
    )
    return action_point_outs(db, user, list(db.scalars(stmt)))


def commitments(outs: list[ActionPointOut]) -> list[ActionPointOut]:
    """Open ones first (soonest deadline first), then done and dropped (newest first)."""
    open_ = [o for o in outs if o.status not in CLOSED]
    closed = [o for o in outs if o.status in CLOSED]
    open_.sort(
        key=lambda o: (
            o.deadline.due_date if o.deadline and o.deadline.due_date else date.max,
            o.title,
        )
    )
    closed.sort(key=lambda o: o.closed_at or o.created_at, reverse=True)
    return open_ + closed


def unread_notifications(db: Session, user: User) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.user_id == user.id,
                Notification.read_at.is_(None),
                shown(db, user.id),  # muted kinds are not counted (14.13)
            )
        )
        or 0
    )


def counts(day: MyDay, confirm: ToConfirm, unread: int) -> Counts:
    return Counts(
        overdue=len(day.overdue),
        to_confirm=confirm.count,
        awaiting_acceptance=len(day.awaiting_acceptance),
        inbox=len(confirm.approvals) + len(confirm.proposals) + unread,
    )


def build_home(db: Session, user: User, today: date | None = None) -> HomeOut:
    today = today or local_today()
    outs = my_action_points(db, user)
    day = my_day(outs, user, today)
    confirm = to_confirm(db, user)
    return HomeOut(
        my_day=day,
        blockers=blockers(db, user, outs),
        to_confirm=confirm,
        meetings=meetings(db, user, outs),
        commitments=commitments(outs),
        counts=counts(day, confirm, unread_notifications(db, user)),
    )


def build_counts(db: Session, user: User, today: date | None = None) -> Counts:
    outs = my_action_points(db, user)
    return counts(
        my_day(outs, user, today or local_today()),
        to_confirm(db, user),
        unread_notifications(db, user),
    )


def shown_meeting_ids(home: HomeOut) -> set[uuid.UUID]:
    """Every meeting whose data the page shows (for break-glass read audits)."""
    ids = {m.id for m in home.meetings}
    ids |= {o.origin_conversation_id for o in home.commitments}
    ids |= {s.conversation_id for s in home.to_confirm.speakers}
    ids |= {p.conversation_id for p in home.to_confirm.proposals}
    for b in home.blockers.blocking_me + home.blockers.waiting_on_me:
        ids.add(b.point.origin_conversation_id)
        if b.waiting_on and b.waiting_on.point:
            ids.add(b.waiting_on.point.origin_conversation_id)
    return ids
