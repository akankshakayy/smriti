"""What the Smriti Assistant can do for a person (plan 11.8), as registered tools.

Every tool acts with the signed-in person's own permissions and nothing more: each
handler calls the same code as the app's own endpoint (the same access checks,
refusals and audit entries), so the assistant can never do what the person could
not do on the page. Read tools (find, open, list) run at once. Anything that
changes, shares, deletes or invites is a WRITE tool: the harness pauses it as a
tool approval and the person confirms it on screen (the chat card) before it runs;
admin changes (inviting people, roles, organization details) then also need a
second admin (maker-checker, `assistant.admin_changes`). Security settings (sign-in,
cloud allow-list, break-glass, AI and tool switches) have no tool at all.

`META` says, per tool, how the chat shows it: the confirmation text (written by
code from the arguments, never by the LLM, so what the person confirms is exactly
what runs), whether its result goes back to the planner, and whether it ends the
turn. Results name meetings, action points and people by id only; the chat looks
their titles up when it is read, with the reader's access checked again.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.dependencies import require_conversation_access
from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.actions.access import restrict_action_points
from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.agent.tools import RiskLevel, ToolContext, tool
from smriti_backend.assistant import guide
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import Conversation, MeetingType

MAX_FOUND = 8


class ActionRefused(Exception):
    """The app refused the action; the message says why in plain words."""


@dataclass(frozen=True)
class Meta:
    # The confirmation text for a write tool (or what a read tool did), from code.
    describe: Callable[[Session, User, dict[str, Any]], str]
    feeds_back: bool = False  # its result goes back to the planner (ids to act on)
    ends_turn: bool = False  # navigation and searches end the turn
    admin_only: bool = False
    # The confirmation card asks the person to type the meeting's title.
    needs_title: bool = False


META: dict[str, Meta] = {}


def _factory(db: Session) -> sessionmaker[Session]:
    return sessionmaker(bind=db.get_bind(), expire_on_commit=False)


def _refused(exc: HTTPException) -> ActionRefused:
    return ActionRefused(str(exc.detail))


def _conversation(
    ctx: ToolContext,
    conversation_id: uuid.UUID,
    level: AccessLevel = AccessLevel.VIEWER,
    action: AuditAction = AuditAction.READ,
) -> Conversation:
    """The meeting, if the person has `level` access (the app's own check, audited
    when denied); otherwise refused as the page would."""
    check = require_conversation_access(level, action)
    try:
        return check(
            conversation_id=conversation_id,
            user=ctx.user,
            db=ctx.db,
            factory=_factory(ctx.db),
            request=None,  # type: ignore[arg-type]
        )
    except HTTPException as exc:
        if exc.status_code == 404:
            raise ActionRefused("you cannot open that meeting, or it does not exist") from exc
        raise ActionRefused(f"you need {level.value} access to that meeting") from exc


def _title(db: Session, user: User, conversation_id: object) -> str:
    try:
        cid = uuid.UUID(str(conversation_id))
    except ValueError:
        return "a meeting"
    stmt = restrict_to_accessible(
        select(Conversation.title).where(Conversation.id == cid), user, Conversation.id
    )
    title = db.scalar(stmt)
    return f"“{title}”" if title else "a meeting you cannot open"


def _person(db: Session, user: User, user_id: object) -> str:
    try:
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return "someone"
    person = db.get(User, uid)
    if person is None or person.organization_id != user.organization_id:
        return "someone not in your organization"
    return person.display_name or person.username


def _point(db: Session, user: User, point_id: object) -> str:
    try:
        pid = uuid.UUID(str(point_id))
    except ValueError:
        return "an action point"
    title = db.scalar(
        restrict_action_points(select(ActionPoint.title).where(ActionPoint.id == pid), user)
    )
    return f"“{title}”" if title else "an action point you cannot open"


def _app_tool(
    name: str,
    description: str,
    args: type[BaseModel],
    risk: RiskLevel,
    meta: Meta,
) -> Callable[[Callable[[ToolContext, Any], Any]], Callable[[ToolContext, Any], Any]]:
    META[name] = meta
    return tool(name, description, args, risk)


# ---- Read: navigation and finding things -------------------------------------------


class OpenPageArgs(BaseModel):
    page: str = Field(
        max_length=60,
        description="The id of an app guide section whose page to open, e.g. actions, "
        "voice, settings-profile, admin-users",
    )


@_app_tool(
    "open_page",
    "Open a page of the app (by its guide section id). Admin pages for admins only.",
    OpenPageArgs,
    RiskLevel.READ,
    Meta(describe=lambda db, u, a: f"Open {a.get('page')}", ends_turn=True),
)
def open_page(ctx: ToolContext, args: OpenPageArgs) -> dict[str, Any]:
    section = guide.by_id().get(args.page)
    if section is None or ":" in section.route:
        raise ActionRefused("there is no such page")
    if section.who == "admin" and ctx.user.role != Role.ADMIN:
        raise ActionRefused("that page is for admins")
    return {"navigate": section.route, "page": section.id}


class FindMeetingsArgs(BaseModel):
    query: str | None = Field(
        default=None, max_length=200, description="Words from the title; empty = newest"
    )
    date_from: date | None = Field(default=None, description="YYYY-MM-DD, inclusive")
    date_to: date | None = Field(default=None, description="YYYY-MM-DD, inclusive")
    mine_only: bool = Field(default=False, description="Only meetings I own")


@_app_tool(
    "find_meetings",
    "Find meetings the person can open, by title words and dates (newest first). "
    "Gives ids to act on. Never their content.",
    FindMeetingsArgs,
    RiskLevel.READ,
    Meta(describe=lambda db, u, a: "Find meetings", feeds_back=True),
)
def find_meetings(ctx: ToolContext, args: FindMeetingsArgs) -> dict[str, Any]:
    stmt = select(Conversation).order_by(Conversation.created_at.desc()).limit(MAX_FOUND)
    if args.query:
        words = [w for w in args.query.split() if w][:6]
        for word in words:
            stmt = stmt.where(Conversation.title.ilike(f"%{_like(word)}%", escape="\\"))
    if args.date_from:
        stmt = stmt.where(func.date(Conversation.created_at) >= args.date_from)
    if args.date_to:
        stmt = stmt.where(func.date(Conversation.created_at) <= args.date_to)
    if args.mine_only:
        stmt = stmt.where(Conversation.owner_id == ctx.user.id)
    rows = ctx.db.scalars(restrict_to_accessible(stmt, ctx.user, Conversation.id)).all()
    record(
        ctx.db,
        actor_id=ctx.user.id,
        action=AuditAction.READ,
        resource_type="conversation_list",
        details={"via": "assistant", "count": len(rows)},
    )
    return {
        "meetings": [
            {
                "id": str(c.id),
                "title": c.title,
                "date": c.created_at.date().isoformat(),
                "type": c.meeting_type.value,
                "owner": c.owner_id == ctx.user.id,
                "recording_open": c.recording_completed_at is None,
            }
            for c in rows
        ]
    }


def _like(word: str) -> str:
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


TABS = Literal["transcript", "summary", "decisions", "commitments", "actions", "speakers"]


class OpenMeetingArgs(BaseModel):
    conversation_id: uuid.UUID
    tab: TABS | None = None


@_app_tool(
    "open_meeting",
    "Open a meeting's page (optionally a tab: summary, decisions, commitments, actions, "
    "speakers, transcript).",
    OpenMeetingArgs,
    RiskLevel.READ,
    Meta(
        describe=lambda db, u, a: f"Open {_title(db, u, a.get('conversation_id'))}", ends_turn=True
    ),
)
def open_meeting(ctx: ToolContext, args: OpenMeetingArgs) -> dict[str, Any]:
    conversation = _conversation(ctx, args.conversation_id)
    path = f"/conversations/{conversation.id}"
    if args.tab and args.tab != "transcript":
        path += f"?tab={args.tab}"
    return {"navigate": path, "conversation_id": str(conversation.id)}


class SearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=300, description="What to look for, any language")


@_app_tool(
    "search_meetings",
    "Open the full transcript search for words said in meetings (results on the "
    "Search page, with the person's permissions).",
    SearchArgs,
    RiskLevel.READ,
    Meta(describe=lambda db, u, a: f"Search for “{a.get('query')}”", ends_turn=True),
)
def search_meetings(ctx: ToolContext, args: SearchArgs) -> dict[str, Any]:
    from urllib.parse import quote

    # The Search page runs the search itself (permissions in SQL); nothing is read here.
    return {"navigate": f"/search?q={quote(args.query)}"}


class FindPeopleArgs(BaseModel):
    name: str = Field(min_length=1, max_length=100, description="A name or part of it")


@_app_tool(
    "find_people",
    "Find colleagues in the person's organization by name (to share with or assign to).",
    FindPeopleArgs,
    RiskLevel.READ,
    Meta(describe=lambda db, u, a: f"Find “{a.get('name')}”", feeds_back=True),
)
def find_people(ctx: ToolContext, args: FindPeopleArgs) -> dict[str, Any]:
    pattern = f"%{_like(args.name.strip())}%"
    rows = ctx.db.scalars(
        select(User)
        .where(
            User.organization_id == ctx.user.organization_id,
            User.is_active.is_(True),
            or_(
                User.display_name.ilike(pattern, escape="\\"),
                User.username.ilike(pattern, escape="\\"),
            ),
        )
        .order_by(User.display_name)
        .limit(MAX_FOUND)
    ).all()
    return {
        "people": [
            {"id": str(p.id), "name": p.display_name or p.username, "you": p.id == ctx.user.id}
            for p in rows
        ]
    }


class MyActionPointsArgs(BaseModel):
    status: Literal["open", "overdue", "done", "all"] = "open"
    conversation_id: uuid.UUID | None = Field(default=None, description="Only this meeting's")


@_app_tool(
    "list_action_points",
    "List action points: by default open ones assigned to the person; or a meeting's.",
    MyActionPointsArgs,
    RiskLevel.READ,
    Meta(describe=lambda db, u, a: "List action points", feeds_back=True),
)
def list_action_points(ctx: ToolContext, args: MyActionPointsArgs) -> dict[str, Any]:
    from smriti_backend.actions.models import ActionStatus

    stmt = restrict_action_points(select(ActionPoint), ctx.user)
    if args.conversation_id is not None:
        stmt = stmt.where(ActionPoint.origin_conversation_id == args.conversation_id)
    else:
        mine = select(ActionPointAssignee.action_point_id).where(
            ActionPointAssignee.user_id == ctx.user.id
        )
        stmt = stmt.where(ActionPoint.id.in_(mine))
    if args.status == "open":
        stmt = stmt.where(ActionPoint.status.not_in([ActionStatus.DONE, ActionStatus.DROPPED]))
    elif args.status == "overdue":
        stmt = stmt.where(ActionPoint.status == ActionStatus.OVERDUE)
    elif args.status == "done":
        stmt = stmt.where(ActionPoint.status == ActionStatus.DONE)
    rows = ctx.db.scalars(stmt.order_by(ActionPoint.created_at.desc()).limit(MAX_FOUND)).all()
    record(
        ctx.db,
        actor_id=ctx.user.id,
        action=AuditAction.READ,
        resource_type="action_point_list",
        details={"via": "assistant", "count": len(rows)},
    )
    mine_rows = {
        a.action_point_id: a
        for a in ctx.db.scalars(
            select(ActionPointAssignee).where(
                ActionPointAssignee.action_point_id.in_([p.id for p in rows]),
                ActionPointAssignee.user_id == ctx.user.id,
            )
        )
    }
    return {
        "action_points": [
            {
                "id": str(p.id),
                "title": p.title,
                "status": p.status.value,
                "meeting_id": str(p.origin_conversation_id),
                "my_assignee_id": str(mine_rows[p.id].id) if p.id in mine_rows else None,
                "my_status": mine_rows[p.id].status.value if p.id in mine_rows else None,
            }
            for p in rows
        ]
    }


# ---- Write: meetings and recordings ------------------------------------------------


class StartRecordingArgs(BaseModel):
    title: str = Field(min_length=1, max_length=300, description="The meeting's name")
    meeting_type: Literal["in_room", "online"] = Field(
        description="in_room: people in the room (the browser records); online: a call "
        "(needs the desktop app for the call's audio)"
    )


def _describe_start(db: Session, user: User, a: dict[str, Any]) -> str:
    where = "in the room" if a.get("meeting_type") == "in_room" else "online"
    return f"Create the meeting “{a.get('title')}” ({where}) and open its recorder"


@_app_tool(
    "start_recording",
    "Create a new meeting and open its recorder. The person still confirms the "
    "recording notice and taps Record on the page.",
    StartRecordingArgs,
    RiskLevel.WRITE,
    Meta(describe=_describe_start, ends_turn=True),
)
def start_recording(ctx: ToolContext, args: StartRecordingArgs) -> dict[str, Any]:
    from smriti_backend.conversations.router import (
        CreateConversationRequest,
        create_conversation,
    )

    try:
        out = create_conversation(
            CreateConversationRequest(
                title=args.title, meeting_type=MeetingType(args.meeting_type)
            ),
            ctx.user,
            ctx.db,
            None,  # type: ignore[arg-type]
        )
    except HTTPException as exc:
        raise _refused(exc) from exc
    return {
        "done": f"Created “{args.title}”. Confirm the recording notice and tap Record.",
        "navigate": f"/conversations/{out.id}?record=1",
        "conversation_id": str(out.id),
    }


class NoArgs(BaseModel):
    pass


@_app_tool(
    "stop_recording",
    "Stop the recording that is running in this browser (the meeting is then processed).",
    NoArgs,
    RiskLevel.WRITE,
    Meta(describe=lambda db, u, a: "Stop the recording running on this page", ends_turn=True),
)
def stop_recording(ctx: ToolContext, args: NoArgs) -> dict[str, Any]:
    # The recorder runs in the person's browser: the page stops it (and the upload's
    # own endpoints audit it). Nothing to change here.
    return {"done": "Stopping the recording…", "client": "stop_recording"}


class MeetingArgs(BaseModel):
    conversation_id: uuid.UUID


@_app_tool(
    "continue_recording",
    "Reopen a finished recording to record or upload more (the meeting's owner).",
    MeetingArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Reopen {_title(db, u, a.get('conversation_id'))} to record more"
        ),
        ends_turn=True,
    ),
)
def continue_recording(ctx: ToolContext, args: MeetingArgs) -> dict[str, Any]:
    from smriti_backend.recordings.router import continue_recording as endpoint

    conversation = _conversation(ctx, args.conversation_id, AccessLevel.OWNER, AuditAction.EDIT)
    try:
        endpoint(conversation, ctx.user, ctx.db, None)  # type: ignore[arg-type]
    except HTTPException as exc:
        raise _refused(exc) from exc
    return {
        "done": f"Reopened {_title(ctx.db, ctx.user, conversation.id)}. Confirm the notice "
        "and tap Record.",
        "navigate": f"/conversations/{conversation.id}?record=1",
    }


class RunAgainArgs(BaseModel):
    conversation_id: uuid.UUID
    model: str | None = Field(
        default=None,
        max_length=40,
        description="indic_worker (Indic-Transcribe, the default), faster_whisper or "
        "sarvam; empty = the default",
    )


@_app_tool(
    "run_again",
    "Transcribe a meeting again with a chosen model, as a new version that waits until "
    "someone chooses it (editors).",
    RunAgainArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Transcribe {_title(db, u, a.get('conversation_id'))} "
            f"again with {a.get('model') or 'Indic-Transcribe'}"
        ),
        ends_turn=True,
    ),
)
def run_again(ctx: ToolContext, args: RunAgainArgs) -> dict[str, Any]:
    from smriti_backend.runs import router as runs

    conversation = _conversation(ctx, args.conversation_id, AccessLevel.EDITOR, AuditAction.EDIT)
    model = args.model or "indic_worker"
    from smriti_backend.jobs import get_job_queue
    from smriti_backend.settings import get_settings

    try:
        runs.request_run(
            runs.RunIn(kind="transcribe", model=model),
            conversation,
            ctx.user,
            ctx.db,
            get_job_queue(),
            get_settings(),
            None,  # type: ignore[arg-type]
        )
    except HTTPException as exc:
        raise _refused(exc) from exc
    return {
        "done": f"Started: {_title(ctx.db, ctx.user, conversation.id)} is being transcribed "
        "again. The new version waits on the meeting page until you choose it.",
        "navigate": f"/conversations/{conversation.id}",
    }


class ShareArgs(BaseModel):
    conversation_id: uuid.UUID
    user_id: uuid.UUID = Field(description="The colleague's id (from find_people)")
    level: Literal["viewer", "editor"] = "viewer"


@_app_tool(
    "share_meeting",
    "Share a meeting the person owns with a colleague, as viewer or editor.",
    ShareArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Share {_title(db, u, a.get('conversation_id'))} with "
            f"{_person(db, u, a.get('user_id'))} as {a.get('level', 'viewer')}"
        )
    ),
)
def share_meeting(ctx: ToolContext, args: ShareArgs) -> dict[str, Any]:
    from smriti_backend.conversations.router import ShareRequest, share_conversation

    conversation = _conversation(ctx, args.conversation_id, AccessLevel.OWNER, AuditAction.SHARE)
    try:
        share_conversation(
            ShareRequest(user_id=args.user_id, level=AccessLevel(args.level)),
            conversation,
            ctx.user,
            ctx.db,
            None,  # type: ignore[arg-type]
        )
    except HTTPException as exc:
        raise _refused(exc) from exc
    return {
        "done": f"Shared {_title(ctx.db, ctx.user, conversation.id)} with "
        f"{_person(ctx.db, ctx.user, args.user_id)} as {args.level}."
    }


class DeleteMeetingArgs(BaseModel):
    conversation_id: uuid.UUID
    # Typed by the person on the confirmation card, never filled in by the assistant.
    confirm_title: str | None = Field(default=None, max_length=500)


@_app_tool(
    "delete_meeting",
    "Delete a meeting the person owns, for good. The person types its title to confirm.",
    DeleteMeetingArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Delete {_title(db, u, a.get('conversation_id'))} and "
            "everything made from it, for good"
        ),
        needs_title=True,
    ),
)
def delete_meeting(ctx: ToolContext, args: DeleteMeetingArgs) -> dict[str, Any]:
    # Checked here, deleted by the page: once the person has confirmed, the page calls
    # the meeting's own delete endpoint (owner, typed title, maker-checker when set),
    # which also removes this confirmation (it holds the meeting's id and title).
    # Deleting from inside the confirmation would wait on that very row.
    if not args.confirm_title:
        raise ActionRefused("type the meeting's title to delete it")
    conversation = _conversation(ctx, args.conversation_id, AccessLevel.OWNER, AuditAction.DELETE)
    if args.confirm_title.strip() != conversation.title.strip():
        raise ActionRefused("the title you typed does not match the meeting's title")
    return {
        "done": "Deleting the meeting…",
        "client": "delete_meeting",
        "conversation_id": str(conversation.id),
    }


# ---- Write: action points --------------------------------------------------------


class CreatePointArgs(BaseModel):
    conversation_id: uuid.UUID = Field(description="The meeting it comes from (editors)")
    title: str = Field(min_length=3, max_length=500)
    assignee_user_id: uuid.UUID | None = Field(default=None, description="From find_people")
    due: date | None = Field(default=None, description="YYYY-MM-DD, set by the person")


def _describe_create(db: Session, user: User, a: dict[str, Any]) -> str:
    text = (
        f"Add the action point “{a.get('title')}” to {_title(db, user, a.get('conversation_id'))}"
    )
    if a.get("assignee_user_id"):
        text += f", assigned to {_person(db, user, a['assignee_user_id'])}"
    if a.get("due"):
        text += f", due {a['due']}"
    return text


@_app_tool(
    "create_action_point",
    "Add an action point to a meeting the person can edit, optionally assigned to a "
    "colleague with a due date (both set by the person, never guessed).",
    CreatePointArgs,
    RiskLevel.WRITE,
    Meta(describe=_describe_create),
)
def create_action_point(ctx: ToolContext, args: CreatePointArgs) -> dict[str, Any]:
    from smriti_backend.actions.manual import create_manual

    conversation = _conversation(ctx, args.conversation_id, AccessLevel.EDITOR, AuditAction.EDIT)
    try:
        point = create_manual(
            ctx.db,
            ctx.user,
            conversation,
            title=args.title,
            assignee_user_id=args.assignee_user_id,
            due=args.due,
        )
    except ValueError as exc:
        raise ActionRefused(str(exc)) from exc
    return {"done": f"Added “{point.title}”.", "navigate": f"/actions?point={point.id}"}


class EditPointArgs(BaseModel):
    action_point_id: uuid.UUID
    title: str = Field(min_length=1, max_length=500)


@_app_tool(
    "edit_action_point",
    "Change an action point's title (editors of its meeting).",
    EditPointArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Rename {_point(db, u, a.get('action_point_id'))} to “{a.get('title')}”"
        )
    ),
)
def edit_action_point(ctx: ToolContext, args: EditPointArgs) -> dict[str, Any]:
    from smriti_backend.actions.router import TitleIn
    from smriti_backend.actions.router import edit_action_point as endpoint
    from smriti_backend.telemetry import get_telemetry

    try:
        endpoint(
            args.action_point_id,
            TitleIn(title=args.title),
            ctx.user,
            ctx.db,
            None,  # type: ignore[arg-type]
            get_telemetry(),
        )
    except HTTPException as exc:
        raise _refused(exc) from exc
    return {"done": f"Renamed it to “{args.title}”."}


class PointStatusArgs(BaseModel):
    action_point_id: uuid.UUID
    status: Literal["pending", "in_progress", "blocked", "done"] = Field(
        description="The person's own status on it"
    )


@_app_tool(
    "set_my_action_status",
    "Mark the person's own part of an action point pending, in progress, blocked or done.",
    PointStatusArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Mark your part of {_point(db, u, a.get('action_point_id'))} "
            f"as {str(a.get('status', '')).replace('_', ' ')}"
        )
    ),
)
def set_my_action_status(ctx: ToolContext, args: PointStatusArgs) -> dict[str, Any]:
    from smriti_backend.actions.models import AssigneeStatus
    from smriti_backend.actions.router import AssigneeStatusIn, set_assignee_status

    visible = ctx.db.scalar(
        restrict_action_points(
            select(ActionPoint.id).where(ActionPoint.id == args.action_point_id), ctx.user
        )
    )
    assignee = ctx.db.scalars(
        select(ActionPointAssignee).where(
            ActionPointAssignee.action_point_id == args.action_point_id,
            ActionPointAssignee.user_id == ctx.user.id,
        )
    ).first()
    if visible is None or assignee is None:
        raise ActionRefused("you are not assigned to that action point")
    try:
        set_assignee_status(
            args.action_point_id,
            assignee.id,
            AssigneeStatusIn(status=AssigneeStatus(args.status)),
            ctx.user,
            ctx.db,
            None,  # type: ignore[arg-type]
        )
    except HTTPException as exc:
        raise _refused(exc) from exc
    return {"done": f"Marked your part as {args.status.replace('_', ' ')}."}


class ClosePointArgs(BaseModel):
    action_point_id: uuid.UUID
    status: Literal["done", "dropped"] = "done"
    reason: str = Field(min_length=3, max_length=500, description="Why, in the person's words")


@_app_tool(
    "close_action_point",
    "Close a whole action point as done or dropped, with a reason (editors of its meeting).",
    ClosePointArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Close {_point(db, u, a.get('action_point_id'))} as "
            f"{a.get('status', 'done')}: {a.get('reason')}"
        )
    ),
)
def close_action_point(ctx: ToolContext, args: ClosePointArgs) -> dict[str, Any]:
    from smriti_backend.actions.router import CloseIn
    from smriti_backend.actions.router import close_action_point as endpoint

    try:
        endpoint(
            args.action_point_id,
            CloseIn(status=args.status, reason=args.reason),
            ctx.user,
            ctx.db,
            None,  # type: ignore[arg-type]
        )
    except HTTPException as exc:
        raise _refused(exc) from exc
    return {"done": f"Closed as {args.status}."}


# ---- Write: the person's own settings ----------------------------------------------


class SettingsArgs(BaseModel):
    theme: Literal["light", "dark", "system"] | None = None
    summary_language: Literal["English", "Hindi"] | None = Field(
        default=None, description="Language of new summaries of meetings I own"
    )
    time_zone: str | None = Field(
        default=None, max_length=60, description="IANA, e.g. Asia/Kolkata"
    )
    home_page: Literal["my_smriti", "conversations"] | None = Field(
        default=None, description="Start page: my_smriti or conversations (Meetings)"
    )
    display_name: str | None = Field(default=None, max_length=200)


def _describe_settings(db: Session, user: User, a: dict[str, Any]) -> str:
    names = {
        "theme": "theme",
        "summary_language": "summary language",
        "time_zone": "time zone",
        "home_page": "start page",
        "display_name": "name",
    }
    parts = [f"{names[k]} to {v}" for k, v in a.items() if k in names and v is not None]
    return "Change your " + ", ".join(parts) if parts else "Change nothing"


@_app_tool(
    "update_my_settings",
    "Change the person's own settings: theme, summary language, time zone, start page, "
    "display name. Never security settings.",
    SettingsArgs,
    RiskLevel.WRITE,
    Meta(describe=_describe_settings),
)
def update_my_settings(ctx: ToolContext, args: SettingsArgs) -> dict[str, Any]:
    from pydantic import ValidationError

    from smriti_backend.account.router import ProfileIn, save_profile
    from smriti_backend.auth.router import PreferencesIn as ThemeIn
    from smriti_backend.auth.router import set_preferences
    from smriti_backend.home.router import PreferencesIn, save_preferences

    changed = []
    try:
        if args.theme is not None:
            set_preferences(
                ThemeIn.model_validate({"ui_theme": args.theme}), ctx.user, ctx.db, None
            )  # type: ignore[arg-type]
            changed.append("theme")
        prefs = {
            k: v
            for k, v in {
                "summary_language": args.summary_language,
                "time_zone": args.time_zone,
                "home_page": args.home_page,
            }.items()
            if v is not None
        }
        if prefs:
            save_preferences(PreferencesIn.model_validate(prefs), ctx.user, ctx.db, None)  # type: ignore[arg-type]
            changed += [k.replace("_", " ") for k in prefs]
        if args.display_name is not None:
            save_profile(ProfileIn(display_name=args.display_name), ctx.user, ctx.db, None)  # type: ignore[arg-type]
            changed.append("name")
    except HTTPException as exc:
        raise _refused(exc) from exc
    except ValidationError as exc:
        raise ActionRefused(f"not a valid setting: {exc.errors()[0].get('msg')}") from exc
    if not changed:
        raise ActionRefused("nothing to change")
    return {"done": "Saved: " + ", ".join(changed) + "."}


# ---- Admin: through a second admin (maker-checker) ---------------------------------


def _require_admin(ctx: ToolContext) -> None:
    if ctx.user.role != Role.ADMIN:
        raise ActionRefused("only admins can do that")


class InviteArgs(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    role: Literal["member", "admin"] = "member"


@_app_tool(
    "invite_member",
    "Admins: ask to create a colleague's account (another admin approves it).",
    InviteArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Ask another admin to approve an account for "
            f"{a.get('display_name')} ({a.get('role', 'member')})"
        ),
        admin_only=True,
    ),
)
def invite_member(ctx: ToolContext, args: InviteArgs) -> dict[str, Any]:
    from smriti_backend.assistant import admin_changes

    _require_admin(ctx)
    return admin_changes.file(ctx, admin_changes.INVITE, args.model_dump(mode="json"))


class RoleArgs(BaseModel):
    user_id: uuid.UUID = Field(description="From find_people")
    role: Literal["member", "admin"]


@_app_tool(
    "set_member_role",
    "Admins: ask to change a colleague's role (another admin approves it). Never your own.",
    RoleArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Ask another admin to make {_person(db, u, a.get('user_id'))} "
            f"{'an admin' if a.get('role') == 'admin' else 'a member'}"
        ),
        admin_only=True,
    ),
)
def set_member_role(ctx: ToolContext, args: RoleArgs) -> dict[str, Any]:
    from smriti_backend.assistant import admin_changes

    _require_admin(ctx)
    if args.user_id == ctx.user.id:
        raise ActionRefused("nobody changes their own role")
    return admin_changes.file(ctx, admin_changes.ROLE, args.model_dump(mode="json"))


class OrgArgs(BaseModel):
    brand_name: str | None = Field(default=None, max_length=100)
    summary_language: Literal["English", "Hindi"] | None = None


@_app_tool(
    "update_organization",
    "Admins: ask to change the organization's display name or default summary language "
    "(another admin approves it). Not sign-in or cloud settings.",
    OrgArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            "Ask another admin to approve: "
            + ", ".join(f"{k.replace('_', ' ')} → {v}" for k, v in a.items() if v is not None)
        ),
        admin_only=True,
    ),
)
def update_organization(ctx: ToolContext, args: OrgArgs) -> dict[str, Any]:
    from smriti_backend.assistant import admin_changes

    _require_admin(ctx)
    payload = {k: v for k, v in args.model_dump(mode="json").items() if v is not None}
    if not payload:
        raise ActionRefused("nothing to change")
    return admin_changes.file(ctx, admin_changes.ORG, payload)


class RemindArgs(BaseModel):
    user_id: uuid.UUID


@_app_tool(
    "remind_voice_enrollment",
    "Admins: send a colleague an in-app reminder to enroll their voice (once a day).",
    RemindArgs,
    RiskLevel.WRITE,
    Meta(
        describe=lambda db, u, a: (
            f"Remind {_person(db, u, a.get('user_id'))} to enroll their voice"
        ),
        admin_only=True,
    ),
)
def remind_voice_enrollment(ctx: ToolContext, args: RemindArgs) -> dict[str, Any]:
    from smriti_backend.speaker_id.enrollment_admin_api import remind

    _require_admin(ctx)
    try:
        remind(args.user_id, ctx.user, ctx.db, None)  # type: ignore[arg-type]
    except HTTPException as exc:
        raise _refused(exc) from exc
    return {"done": f"Reminder sent to {_person(ctx.db, ctx.user, args.user_id)}."}


@_app_tool(
    "setup_checklist",
    "Admins: the new organization's setup steps and which are done (details, people, "
    "glossary, voice enrollment, first meeting).",
    NoArgs,
    RiskLevel.READ,
    Meta(describe=lambda db, u, a: "Check the setup steps", feeds_back=True, admin_only=True),
)
def setup_checklist(ctx: ToolContext, args: NoArgs) -> dict[str, Any]:
    from smriti_backend.assistant.setup import checklist

    _require_admin(ctx)
    return {"steps": checklist(ctx.db, ctx.user)}
