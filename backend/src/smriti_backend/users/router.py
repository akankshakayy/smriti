"""A minimal user directory, so people can pick whom to share a conversation with
or add as attendees.

Shows only active users' id, username and display name; anything more is admin-only
(`/admin/users`).

    GET /users              search by name
    GET /users/suggested    attendees to offer when a meeting starts (10.31): people
                            from my recent meetings (ones I own or attended and can open,
                            last SUGGEST_DAYS days), most shared meetings first, then
                            members of my workspaces. My organization only, never me.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select

from smriti_backend.access.query import direct_conversation_ids
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import User
from smriti_backend.context.models import WorkspaceMember
from smriti_backend.conversations.models import Conversation
from smriti_backend.speaker_id.models import MeetingAttendee

router = APIRouter(prefix="/users", tags=["users"])
SUGGEST_DAYS = 90


class DirectoryUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    display_name: str


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@router.get("", response_model=list[DirectoryUserOut])
def search_users(
    user: CurrentUser,
    db: DbSession,
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> list[DirectoryUserOut]:
    pattern = _like_pattern(q)
    stmt = (
        select(User)
        .where(
            User.is_active.is_(True),
            User.organization_id == user.organization_id,  # plan 22.1
            or_(
                User.username.ilike(pattern, escape="\\"),
                User.display_name.ilike(pattern, escape="\\"),
            ),
        )
        .order_by(User.username)
        .limit(limit)
    )
    users = db.scalars(stmt).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="user_directory",
        details={"query": q, "count": len(users)},
        request=request,
    )
    db.commit()
    return [DirectoryUserOut.model_validate(u) for u in users]


class SuggestedUserOut(DirectoryUserOut):
    # How many of my recent meetings we shared, and whether we share a workspace.
    shared_meetings: int
    workspace: bool


@router.get("/suggested", response_model=list[SuggestedUserOut])
def suggested_attendees(
    user: CurrentUser,
    db: DbSession,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=30)] = 12,
) -> list[SuggestedUserOut]:
    since = datetime.now(UTC) - timedelta(days=SUGGEST_DAYS)
    mine = select(MeetingAttendee.conversation_id).where(MeetingAttendee.user_id == user.id)
    # Meetings I own or attended, that I can open (rule 4: in SQL, no break-glass).
    meetings = select(Conversation.id).where(
        Conversation.id.in_(direct_conversation_ids(user)),
        Conversation.organization_id == user.organization_id,
        or_(Conversation.owner_id == user.id, Conversation.id.in_(mine)),
        Conversation.created_at >= since,
    )
    together = dict(
        db.execute(
            select(
                MeetingAttendee.user_id, func.count(func.distinct(MeetingAttendee.conversation_id))
            )
            .where(
                MeetingAttendee.conversation_id.in_(meetings),
                MeetingAttendee.user_id.is_not(None),
                MeetingAttendee.user_id != user.id,
            )
            .group_by(MeetingAttendee.user_id)
        ).all()
    )
    owners = db.execute(
        select(Conversation.owner_id, func.count())
        .where(Conversation.id.in_(meetings), Conversation.owner_id != user.id)
        .group_by(Conversation.owner_id)
    ).all()
    for owner_id, n in owners:  # the owner is an attendee of their own meeting anyway
        together[owner_id] = max(together.get(owner_id, 0), n)
    my_workspaces = select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)
    colleagues = set(
        db.scalars(
            select(WorkspaceMember.user_id).where(
                WorkspaceMember.workspace_id.in_(my_workspaces), WorkspaceMember.user_id != user.id
            )
        )
    )
    people = {
        u.id: u
        for u in db.scalars(
            select(User).where(
                User.id.in_(set(together) | colleagues),
                User.is_active.is_(True),
                User.organization_id == user.organization_id,
            )
        )
    }
    ranked = sorted(
        people.values(),
        key=lambda u: (-together.get(u.id, 0), u.id not in colleagues, u.display_name.lower()),
    )[:limit]
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="user_directory",
        details={"suggested": len(ranked)},
        request=request,
    )
    db.commit()
    return [
        SuggestedUserOut(
            id=u.id,
            username=u.username,
            display_name=u.display_name,
            shared_meetings=together.get(u.id, 0),
            workspace=u.id in colleagues,
        )
        for u in ranked
    ]
