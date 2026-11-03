"""Workspaces for their members: see the team's notes and pins, write notes, pin
meetings (and, later, documents). Non-members get 404. Audited."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.context.access import restrict_to_member
from smriti_backend.context.models import (
    PinnedItem,
    PinnedItemType,
    PinnedNote,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from smriti_backend.conversations.models import Conversation

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class WorkspaceSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None


class MemberOut(BaseModel):
    user_id: uuid.UUID
    role: WorkspaceRole


class NoteIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20_000)


class NoteUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=20_000)


class NoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    body: str
    author_id: uuid.UUID | None
    updated_at: datetime


class PinIn(BaseModel):
    item_type: PinnedItemType
    item_id: str = Field(min_length=1, max_length=200)
    note: str | None = Field(default=None, max_length=2000)


class PinOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    item_type: PinnedItemType
    item_id: str
    note: str | None
    pinned_by: uuid.UUID | None
    created_at: datetime


class WorkspaceOut(WorkspaceSummaryOut):
    members: list[MemberOut]
    notes: list[NoteOut]
    # Only pins you can open: meetings you have access to (documents: later).
    pins: list[PinOut]


def _workspace(db: DbSession, user: CurrentUser, workspace_id: uuid.UUID) -> Workspace:
    stmt = restrict_to_member(
        select(Workspace).where(Workspace.id == workspace_id), user, Workspace.id
    )
    workspace = db.scalars(stmt).first()
    if workspace is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="workspace not found")
    return workspace


def visible_conversation_pins(
    db: DbSession, user: CurrentUser, pins: list[PinnedItem]
) -> list[PinnedItem]:
    """The pins of meetings `user` can access (and pins of other kinds)."""
    ids = []
    for pin in pins:
        if pin.item_type == PinnedItemType.CONVERSATION:
            try:
                ids.append(uuid.UUID(pin.item_id))
            except ValueError:
                continue
    stmt = select(Conversation.id).where(Conversation.id.in_(ids))
    visible = {str(c) for c in db.scalars(restrict_to_accessible(stmt, user, Conversation.id))}
    return [p for p in pins if p.item_type != PinnedItemType.CONVERSATION or p.item_id in visible]


def _audit(db: DbSession, user: CurrentUser, request: Request, action: AuditAction, kind: str,
           resource_id: object, **details: object) -> None:  # fmt: skip
    record(db, actor_id=user.id, action=action, resource_type=kind, resource_id=resource_id,
           details={k: str(v) for k, v in details.items()} or None, request=request)  # fmt: skip


@router.get("", response_model=list[WorkspaceSummaryOut])
def my_workspaces(user: CurrentUser, db: DbSession) -> list[Workspace]:
    stmt = restrict_to_member(select(Workspace).order_by(Workspace.name), user, Workspace.id)
    return list(db.scalars(stmt))


@router.get("/{workspace_id}", response_model=WorkspaceOut)
def get_workspace(
    workspace_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> WorkspaceOut:
    workspace = _workspace(db, user, workspace_id)
    members = db.scalars(
        select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace.id)
    )
    notes = db.scalars(
        select(PinnedNote)
        .where(PinnedNote.workspace_id == workspace.id)
        .order_by(PinnedNote.updated_at.desc())
    ).all()
    pins = db.scalars(
        select(PinnedItem)
        .where(PinnedItem.workspace_id == workspace.id)
        .order_by(PinnedItem.created_at)
    ).all()
    out = WorkspaceOut(
        id=workspace.id,
        name=workspace.name,
        description=workspace.description,
        members=[MemberOut(user_id=m.user_id, role=m.role) for m in members],
        notes=[NoteOut.model_validate(n) for n in notes],
        pins=[PinOut.model_validate(p) for p in visible_conversation_pins(db, user, list(pins))],
    )
    _audit(db, user, request, AuditAction.READ, "workspace", workspace.id)
    db.commit()
    return out


@router.post("/{workspace_id}/notes", response_model=NoteOut, status_code=201)
def add_note(
    workspace_id: uuid.UUID, body: NoteIn, user: CurrentUser, db: DbSession, request: Request
) -> PinnedNote:
    workspace = _workspace(db, user, workspace_id)
    note = PinnedNote(workspace_id=workspace.id, author_id=user.id, **body.model_dump())
    db.add(note)
    db.flush()
    _audit(db, user, request, AuditAction.CREATE, "pinned_note", note.id, workspace=workspace.id)
    db.commit()
    return note


def _note(db: DbSession, workspace: Workspace, note_id: uuid.UUID) -> PinnedNote:
    note = db.get(PinnedNote, note_id)
    if note is None or note.workspace_id != workspace.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="note not found")
    return note


@router.patch("/{workspace_id}/notes/{note_id}", response_model=NoteOut)
def edit_note(
    workspace_id: uuid.UUID,
    note_id: uuid.UUID,
    body: NoteUpdate,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> PinnedNote:
    note = _note(db, _workspace(db, user, workspace_id), note_id)
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(note, field, value)
    _audit(db, user, request, AuditAction.EDIT, "pinned_note", note.id, fields=sorted(changes))
    db.commit()
    return note


@router.delete("/{workspace_id}/notes/{note_id}", status_code=204)
def delete_note(
    workspace_id: uuid.UUID, note_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> None:
    note = _note(db, _workspace(db, user, workspace_id), note_id)
    _audit(db, user, request, AuditAction.DELETE, "pinned_note", note.id)
    db.delete(note)
    db.commit()


@router.post("/{workspace_id}/pins", response_model=PinOut, status_code=201)
def pin(
    workspace_id: uuid.UUID, body: PinIn, user: CurrentUser, db: DbSession, request: Request
) -> PinnedItem:
    """Pin a meeting you can access (or a document id, for the indexer)."""
    workspace = _workspace(db, user, workspace_id)
    if body.item_type == PinnedItemType.CONVERSATION:
        try:
            cid = uuid.UUID(body.item_id)
        except ValueError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, detail="not a meeting id"
            ) from exc
        stmt = select(Conversation.id).where(Conversation.id == cid)
        if db.scalars(restrict_to_accessible(stmt, user, Conversation.id)).first() is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="conversation not found")
    item = PinnedItem(workspace_id=workspace.id, pinned_by=user.id, **body.model_dump())
    db.add(item)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="already pinned") from exc
    _audit(db, user, request, AuditAction.CREATE, "pinned_item", item.id,
           workspace=workspace.id, item=f"{body.item_type.value}:{body.item_id}")  # fmt: skip
    db.commit()
    return item


@router.delete("/{workspace_id}/pins/{pin_id}", status_code=204)
def unpin(
    workspace_id: uuid.UUID, pin_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> None:
    workspace = _workspace(db, user, workspace_id)
    item = db.get(PinnedItem, pin_id)
    if item is None or item.workspace_id != workspace.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="pin not found")
    _audit(db, user, request, AuditAction.DELETE, "pinned_item", item.id)
    db.delete(item)
    db.commit()
