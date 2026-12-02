"""Organization scope for queries that are not about a meeting (users, glossary,
people, workspaces, audit, snapshots ...). Meeting data is scoped in
`access.query.accessible_conversation_ids`, which every meeting reader already uses.

    stmt = in_org(select(GlossaryTerm), GlossaryTerm.organization_id, user)
    person = same_org_user(db, user, user_id)      # None if missing or elsewhere
"""

import uuid
from typing import Annotated, Any, TypeVar

from fastapi import Depends, HTTPException, status
from sqlalchemy import ColumnElement, Select, or_
from sqlalchemy.orm import InstrumentedAttribute, Session

from smriti_backend.api.deps import DbSession
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.auth.models import User
from smriti_backend.orgs.models import Organization

S = TypeVar("S", bound=Select[Any])


def in_org(stmt: S, column: InstrumentedAttribute[Any], user: User) -> S:
    """Only rows of `user`'s organization."""
    return stmt.where(column == user.organization_id)


def visible_to_admin(
    column: InstrumentedAttribute[Any], admin: User, operator: bool
) -> ColumnElement[bool]:
    """Rows an admin may list: their organization's; operator admins also see
    install-level rows (NULL: a failed sign-in, an LLM call about no meeting)."""
    own = column == admin.organization_id
    return or_(own, column.is_(None)) if operator else own


def admin_may_see(row_org: uuid.UUID | None, admin: User, operator: bool) -> bool:
    return row_org == admin.organization_id or (operator and row_org is None)


def same_org_user(db: Session, user: User, user_id: uuid.UUID | None) -> User | None:
    """The user with this id if they are in `user`'s organization, else None (callers
    answer as if they did not exist)."""
    if user_id is None:
        return None
    other = db.get(User, user_id)
    if other is None or other.organization_id != user.organization_id:
        return None
    return other


def organization_of(db: Session, user: User) -> Organization:
    org = db.get(Organization, user.organization_id)
    assert org is not None  # FK
    return org


def is_operator_admin(db: Session, user: User) -> bool:
    return organization_of(db, user).is_operator


def _operator_admin(admin: AdminUser, db: DbSession) -> User:
    if not is_operator_admin(db, admin):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="only admins of the organization that runs this install can do this",
        )
    return admin


# Install-wide switches and views (AI kill switch, tool switches, Status page, eval
# imports, cross-organization counts): admins of the operator organization only.
OperatorAdmin = Annotated[User, Depends(_operator_admin)]
