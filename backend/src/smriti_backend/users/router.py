"""A minimal user directory, so people can pick whom to share a conversation with.

Shows only active users' id, username and display name; anything more is admin-only
(`/admin/users`).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select

from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import User

router = APIRouter(prefix="/users", tags=["users"])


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
