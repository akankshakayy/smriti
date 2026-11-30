"""Who may see what in the workspace layer. Like conversation access (rule 4),
this filters queries; it is never checked after the fact.

- A workspace, its notes and its pins are visible to its members (and admins
  through the admin API).
- A pinned meeting is visible only to members who can access the meeting
  itself: pinning grants nothing.
"""

import uuid
from typing import Any, TypeVar

from sqlalchemy import Select, select
from sqlalchemy.orm import InstrumentedAttribute

from smriti_backend.auth.models import User
from smriti_backend.context.models import WorkspaceMember

S = TypeVar("S", bound=Select[Any])


def member_workspace_ids(user: User) -> Select[tuple[uuid.UUID]]:
    """SELECT of the ids of the workspaces `user` belongs to."""
    return select(WorkspaceMember.workspace_id).where(
        WorkspaceMember.user_id == user.id,
        WorkspaceMember.organization_id == user.organization_id,  # plan 22.1
    )


def restrict_to_member(stmt: S, user: User, workspace_id_column: InstrumentedAttribute[Any]) -> S:
    """Filter `stmt` to rows of workspaces `user` is a member of."""
    return stmt.where(workspace_id_column.in_(member_workspace_ids(user)))
