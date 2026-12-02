"""Who sees an action point (rule 4, in SQL): anyone who can see its origin
meeting (owner, shared users, an admin under break-glass), and every assignee
who is a Smriti user, always, for their own action points."""

from typing import Any, TypeVar

from sqlalchemy import Select, or_, select

from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import accessible_conversation_ids
from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.auth.models import User

S = TypeVar("S", bound=Select[Any])


def restrict_action_points(stmt: S, user: User) -> S:
    mine = select(ActionPointAssignee.action_point_id).where(ActionPointAssignee.user_id == user.id)
    return stmt.where(
        ActionPoint.organization_id == user.organization_id,  # plan 22.1
        or_(
            ActionPoint.origin_conversation_id.in_(accessible_conversation_ids(user)),
            ActionPoint.id.in_(mine),
        ),
    )


def restrict_editable(stmt: S, user: User) -> S:
    """Editors of the origin meeting (owner and editors): they may close it."""
    return stmt.where(
        ActionPoint.origin_conversation_id.in_(
            accessible_conversation_ids(user, AccessLevel.EDITOR)
        )
    )
