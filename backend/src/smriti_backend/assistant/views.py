"""How the chat shows what the assistant did or proposes (plan 11.8), built when the
message is read: confirmation texts from code (`acts.META`), the live state of each
tool approval (waiting, done, cancelled, failed), and titles and names looked up with
the reader's access checked again, so a meeting they can no longer open is not named.
"""

import uuid
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.actions.access import restrict_action_points
from smriti_backend.actions.models import ActionPoint
from smriti_backend.agent.models import ApprovalStatus, ToolApproval
from smriti_backend.assistant import acts
from smriti_backend.assistant.actor import plain_error
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation


class ItemOut(BaseModel):
    title: str
    link: str | None = None
    detail: str | None = None


class ActionOut(BaseModel):
    tool: str
    risk: str
    # done | awaiting_confirmation | cancelled | refused | error
    status: str
    title: str
    error: str | None = None
    approval_id: uuid.UUID | None = None
    # The confirmation card asks the person to type the meeting's title (delete).
    needs_title: bool = False
    done: str | None = None
    navigate: str | None = None
    # Something the page does itself (stop_recording, delete_meeting).
    client: str | None = None
    # A change's arguments (ids), for the card that edits them (the typed title).
    arguments: dict[str, Any] | None = None
    items: list[ItemOut] = []


def _ids(values: list[Any]) -> list[uuid.UUID]:
    out = []
    for v in values:
        try:
            out.append(uuid.UUID(str(v)))
        except ValueError:
            continue
    return out


def _items(db: Session, user: User, result: dict[str, Any]) -> list[ItemOut]:
    items: list[ItemOut] = []
    if ids := _ids(result.get("meetings", [])):
        rows = {
            c.id: c
            for c in db.scalars(
                restrict_to_accessible(
                    select(Conversation).where(Conversation.id.in_(ids)), user, Conversation.id
                )
            )
        }
        items += [
            ItemOut(
                title=rows[i].title,
                link=f"/conversations/{i}",
                detail=rows[i].created_at.date().isoformat(),
            )
            for i in ids
            if i in rows
        ]
    if ids := _ids(result.get("people", [])):
        people = {
            u.id: u
            for u in db.scalars(
                select(User).where(User.id.in_(ids), User.organization_id == user.organization_id)
            )
        }
        items += [
            ItemOut(title=people[i].display_name or people[i].username) for i in ids if i in people
        ]
    if ids := _ids(result.get("action_points", [])):
        points = {
            p.id: p
            for p in db.scalars(
                restrict_action_points(select(ActionPoint).where(ActionPoint.id.in_(ids)), user)
            )
        }
        items += [
            ItemOut(
                title=points[i].title,
                link=f"/actions?point={i}",
                detail=points[i].status.value.replace("_", " "),
            )
            for i in ids
            if i in points
        ]
    for step in result.get("steps", []):
        detail = "done" if step.get("done") else "to do"
        if step.get("detail"):
            detail += f" · {step['detail']}"
        items.append(ItemOut(title=str(step.get("title")), link=step.get("link"), detail=detail))
    return items


def _describe(db: Session, user: User, tool: str, arguments: dict[str, Any]) -> str:
    meta = acts.META.get(tool)
    if meta is None:
        return tool.replace("_", " ")
    try:
        return meta.describe(db, user, arguments)
    except Exception:  # a description never breaks the chat
        return tool.replace("_", " ")


def action_outs(db: Session, user: User, actions: list[dict[str, Any]] | None) -> list[ActionOut]:
    if not actions:
        return []
    approval_ids = _ids([a.get("approval_id") for a in actions if a.get("approval_id")])
    approvals = {
        a.id: a
        for a in db.scalars(
            select(ToolApproval).where(
                ToolApproval.id.in_(approval_ids), ToolApproval.requested_for == user.id
            )
        )
    }
    outs = []
    for act in actions:
        tool = str(act.get("tool"))
        meta = acts.META.get(tool)
        out = ActionOut(
            tool=tool,
            risk=str(act.get("risk")),
            status=str(act.get("status")),
            title=_describe(db, user, tool, act.get("arguments") or {}),
            error=act.get("error"),
            needs_title=bool(meta and meta.needs_title),
        )
        approval = None
        if act.get("approval_id"):
            approval = approvals.get(uuid.UUID(act["approval_id"]))
        if approval is not None:
            out.approval_id = approval.id
            args = approval.approved_arguments or approval.arguments
            out.title = _describe(db, user, tool, args)
            out.arguments = {k: v for k, v in args.items() if k != "confirm_title"}
            if approval.status == ApprovalStatus.PENDING:
                out.status = "awaiting_confirmation"
            elif approval.status == ApprovalStatus.REJECTED:
                out.status = "cancelled"
            elif approval.error:
                out.status, out.error = "error", plain_error(approval.error)
            else:
                out.status = "done"
                result = approval.result if isinstance(approval.result, dict) else {}
                out.done = result.get("done")
                out.navigate = result.get("navigate")
                out.client = result.get("client")
        elif act.get("approval_id"):
            out.status, out.error = "error", "this confirmation is no longer available"
        result = act.get("result") or {}
        if out.status == "done" and approval is None:
            out.navigate = result.get("navigate")
            out.items = _items(db, user, result)
        outs.append(out)
    return outs
