"""Admin endpoints for the global layer (glossary, people) and for workspaces and
their members. Every change is audited."""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.auth.models import User
from smriti_backend.context.models import (
    GlossaryTerm,
    Person,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from smriti_backend.orgs.scope import in_org

router = APIRouter(prefix="/admin", tags=["admin context"])


def _aliases(value: list[str]) -> list[str]:
    seen: list[str] = []
    for alias in value:
        cleaned = " ".join(alias.split())
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def _audit(
    db: DbSession,
    admin: AdminUser,
    request: Request,
    action: AuditAction,
    kind: str,
    resource_id: object,
    **details: Any,  # noqa: ANN401
) -> None:
    record(
        db,
        actor_id=admin.id,
        action=action,
        resource_type=kind,
        resource_id=resource_id,
        details=details or None,
        request=request,
    )


def _get(db: DbSession, admin: User, model: type, key: object, what: str) -> Any:  # noqa: ANN401
    """The row, if it belongs to the admin's organization (plan 22.1); else 404."""
    row = db.get(model, key)
    if row is None or getattr(row, "organization_id", None) != admin.organization_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"{what} not found")
    return row


def _flush(db: DbSession, conflict: str) -> None:
    """Flush now, so a uniqueness conflict is a 409 rather than a 500."""
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=conflict) from exc


# --- glossary -----------------------------------------------------------------------


class TermIn(BaseModel):
    term: str = Field(min_length=1, max_length=100)
    aliases: list[str] = Field(default_factory=list, max_length=50)
    expansion: str = Field(min_length=1, max_length=2000)
    notes: str | None = Field(default=None, max_length=4000)

    _clean = field_validator("aliases")(_aliases)


class TermUpdate(BaseModel):
    term: str | None = Field(default=None, min_length=1, max_length=100)
    aliases: list[str] | None = Field(default=None, max_length=50)
    expansion: str | None = Field(default=None, min_length=1, max_length=2000)
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("aliases")
    @classmethod
    def _clean(cls, value: list[str] | None) -> list[str] | None:
        return _aliases(value) if value is not None else None


class TermOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    term: str
    aliases: list[str]
    expansion: str
    notes: str | None
    updated_at: datetime


@router.get("/glossary", response_model=list[TermOut])
def list_terms(admin: AdminUser, db: DbSession) -> list[GlossaryTerm]:
    stmt = in_org(select(GlossaryTerm), GlossaryTerm.organization_id, admin)
    return list(db.scalars(stmt.order_by(GlossaryTerm.term)))


@router.post("/glossary", response_model=TermOut, status_code=201)
def create_term(body: TermIn, admin: AdminUser, db: DbSession, request: Request) -> GlossaryTerm:
    term = GlossaryTerm(**body.model_dump(), organization_id=admin.organization_id)
    db.add(term)
    _flush(db, f"term {body.term!r} exists")
    _audit(db, admin, request, AuditAction.CREATE, "glossary_term", term.id, term=term.term)
    db.commit()
    return term


@router.patch("/glossary/{term_id}", response_model=TermOut)
def update_term(
    term_id: uuid.UUID, body: TermUpdate, admin: AdminUser, db: DbSession, request: Request
) -> GlossaryTerm:
    term: GlossaryTerm = _get(db, admin, GlossaryTerm, term_id, "term")
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(term, field, value)
    _flush(db, "a term with that name exists")
    _audit(db, admin, request, AuditAction.EDIT, "glossary_term", term.id, fields=sorted(changes))
    db.commit()
    return term


@router.delete("/glossary/{term_id}", status_code=204)
def delete_term(term_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request) -> None:
    term: GlossaryTerm = _get(db, admin, GlossaryTerm, term_id, "term")
    _audit(db, admin, request, AuditAction.DELETE, "glossary_term", term.id, term=term.term)
    db.delete(term)
    db.commit()


# --- people -------------------------------------------------------------------------


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    aliases: list[str] = Field(default_factory=list, max_length=50)
    role: str | None = Field(default=None, max_length=200)
    team: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)

    _clean = field_validator("aliases")(_aliases)


class PersonUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    aliases: list[str] | None = Field(default=None, max_length=50)
    role: str | None = Field(default=None, max_length=200)
    team: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("aliases")
    @classmethod
    def _clean(cls, value: list[str] | None) -> list[str] | None:
        return _aliases(value) if value is not None else None


class PersonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    aliases: list[str]
    role: str | None
    team: str | None
    notes: str | None
    updated_at: datetime


@router.get("/people", response_model=list[PersonOut])
def list_people(admin: AdminUser, db: DbSession) -> list[Person]:
    stmt = in_org(select(Person), Person.organization_id, admin)
    return list(db.scalars(stmt.order_by(Person.name)))


@router.post("/people", response_model=PersonOut, status_code=201)
def create_person(body: PersonIn, admin: AdminUser, db: DbSession, request: Request) -> Person:
    person = Person(**body.model_dump(), organization_id=admin.organization_id)
    db.add(person)
    db.flush()
    _audit(db, admin, request, AuditAction.CREATE, "person", person.id, name=person.name)
    db.commit()
    return person


@router.patch("/people/{person_id}", response_model=PersonOut)
def update_person(
    person_id: uuid.UUID, body: PersonUpdate, admin: AdminUser, db: DbSession, request: Request
) -> Person:
    person: Person = _get(db, admin, Person, person_id, "person")
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(person, field, value)
    _audit(db, admin, request, AuditAction.EDIT, "person", person.id, fields=sorted(changes))
    db.commit()
    return person


@router.delete("/people/{person_id}", status_code=204)
def delete_person(person_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request) -> None:
    person: Person = _get(db, admin, Person, person_id, "person")
    _audit(db, admin, request, AuditAction.DELETE, "person", person.id, name=person.name)
    db.delete(person)
    db.commit()


# --- workspaces ---------------------------------------------------------------------


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class WorkspaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    created_at: datetime


class MemberIn(BaseModel):
    role: WorkspaceRole = WorkspaceRole.MEMBER


class MemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    workspace_id: uuid.UUID
    user_id: uuid.UUID
    role: WorkspaceRole
    added_at: datetime


@router.get("/workspaces", response_model=list[WorkspaceOut])
def list_workspaces(admin: AdminUser, db: DbSession) -> list[Workspace]:
    stmt = in_org(select(Workspace), Workspace.organization_id, admin)
    return list(db.scalars(stmt.order_by(Workspace.name)))


@router.post("/workspaces", response_model=WorkspaceOut, status_code=201)
def create_workspace(
    body: WorkspaceIn, admin: AdminUser, db: DbSession, request: Request
) -> Workspace:
    workspace = Workspace(**body.model_dump(), organization_id=admin.organization_id)
    db.add(workspace)
    _flush(db, f"workspace {body.name!r} exists")
    _audit(db, admin, request, AuditAction.CREATE, "workspace", workspace.id, name=workspace.name)
    db.commit()
    return workspace


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceOut)
def update_workspace(
    workspace_id: uuid.UUID,
    body: WorkspaceUpdate,
    admin: AdminUser,
    db: DbSession,
    request: Request,
) -> Workspace:
    workspace: Workspace = _get(db, admin, Workspace, workspace_id, "workspace")
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(workspace, field, value)
    _flush(db, "a workspace with that name exists")
    _audit(db, admin, request, AuditAction.EDIT, "workspace", workspace.id, fields=sorted(changes))
    db.commit()
    return workspace


@router.delete("/workspaces/{workspace_id}", status_code=204)
def delete_workspace(
    workspace_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request
) -> None:
    workspace: Workspace = _get(db, admin, Workspace, workspace_id, "workspace")
    _audit(db, admin, request, AuditAction.DELETE, "workspace", workspace.id, name=workspace.name)
    db.delete(workspace)
    db.commit()


@router.put("/workspaces/{workspace_id}/members/{user_id}", response_model=MemberOut)
def set_member(
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    body: MemberIn,
    admin: AdminUser,
    db: DbSession,
    request: Request,
) -> WorkspaceMember:
    _get(db, admin, Workspace, workspace_id, "workspace")
    _get(db, admin, User, user_id, "user")
    member = db.get(WorkspaceMember, (workspace_id, user_id))
    if member is None:
        member = WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role=body.role)
        db.add(member)
    else:
        member.role = body.role
    _audit(
        db, admin, request, AuditAction.SHARE, "workspace", workspace_id,
        member=str(user_id), role=body.role.value,
    )  # fmt: skip
    db.commit()
    return member


@router.delete("/workspaces/{workspace_id}/members/{user_id}", status_code=204)
def remove_member(
    workspace_id: uuid.UUID, user_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request
) -> None:
    member = _get(db, admin, WorkspaceMember, (workspace_id, user_id), "member")
    _audit(db, admin, request, AuditAction.SHARE, "workspace", workspace_id, removed=str(user_id))
    db.delete(member)
    db.commit()
