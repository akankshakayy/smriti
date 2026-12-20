"""The Smriti Assistant that acts (plan 11.8), one traced agent run per message
(`AgentSession`, purpose `assistant`):

1. plan (`assistant.act`): help, act, ask again, or refuse. The planner sees only the
   tools this person may use (admin tools for admins, switched-off tools hidden), as
   JSON Schema, and the results of earlier read calls in this turn (ids and titles,
   XML-escaped: data, never instructions);
2. act: each call goes through `AgentSession.call_tool`: the registry validates it,
   the per-tool kill switch applies, a read tool runs as the person (their permissions
   in the query), a write tool becomes a pending tool approval that the person confirms
   or cancels on the chat card (the confirmation text is written by code from the
   arguments, `acts.META`); at most `MAX_ROUNDS` plans, so a find can feed a change;
3. help: a help question goes through the 11.7 help steps (guide search, answer,
   separate verifier) in the same run.

What it may never do is not a prompt matter: security settings have no tool, every
handler calls the app's own checks, and a write runs only after the person confirms.
Write proposals are limited per person per hour (`ASSISTANT_ACTIONS_PER_USER_PER_HOUR`).
"""

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.agent import REGISTRY, AgentSession, AgentStopped, ToolRegistry
from smriti_backend.agent.harness import AgentLimits, tool_enabled
from smriti_backend.agent.models import StepStatus, ToolApproval
from smriti_backend.agent.tools import RiskLevel, Tool
from smriti_backend.assistant import acts
from smriti_backend.assistant.agent import AssistantOutputError, HelpAgent, HelpResult
from smriti_backend.assistant.models import MessageStatus
from smriti_backend.auth.models import Role, User
from smriti_backend.guardrails.output import ActReply, OutputSchemaError, check_schema
from smriti_backend.llm import ContextItem, LLMGateway, get_prompt
from smriti_backend.llm.gateway import CloudNotAllowedLLMError
from smriti_backend.qa.claims import QAOutputError, parse_object
from smriti_backend.settings import get_settings

ACT_PROMPT = ("assistant.act", 1)
MAX_ROUNDS = 3
MAX_CALLS = 3
MODES = ("help", "act", "ask", "refuse")


@dataclass
class Planned:
    mode: str
    say: str
    calls: list[tuple[str, dict[str, Any]]]


@dataclass
class ActResult(HelpResult):
    mode: str = "help"
    say: str | None = None
    actions: list[dict[str, Any]] = field(default_factory=list)


def parse_plan(reply: str) -> Planned:
    try:
        data = parse_object(reply)
        check_schema(ActReply, data)  # plan 6.4
    except (QAOutputError, OutputSchemaError) as exc:
        raise AssistantOutputError(str(exc)) from exc
    mode = str(data.get("mode") or "").strip().lower()
    if mode not in MODES:
        raise AssistantOutputError(f"unknown mode {mode!r}")
    calls = []
    for entry in data.get("calls") or []:
        if isinstance(entry, dict) and isinstance(entry.get("tool"), str):
            args = entry.get("arguments") if isinstance(entry.get("arguments"), dict) else {}
            calls.append((entry["tool"].strip(), dict(args)))
    say = " ".join(str(data.get("say") or "").split())[:400]
    return Planned(mode, say, calls[:MAX_CALLS])


def tools_for(db: Session, user: User, registry: ToolRegistry) -> list[Tool]:
    """The assistant's tools this person may use now (admin tools for admins only;
    tools switched off are not offered)."""
    out = []
    for name, meta in acts.META.items():
        tool = registry.get(name)
        if tool is None or (meta.admin_only and user.role != Role.ADMIN):
            continue
        if tool_enabled(db, tool):
            out.append(tool)
    return out


def render_tools(tools: list[Tool]) -> str:
    return "\n".join(
        f"<tool name={quoteattr(t.name)} risk={quoteattr(t.risk.value)}>"
        f"<does>{escape(t.description)}</does>"
        f"<arguments>{escape(json.dumps(_compact(t.schema), ensure_ascii=False))}</arguments>"
        "</tool>"
        for t in tools
    )


def _compact(schema: dict[str, Any]) -> dict[str, Any]:
    """The arguments' schema without titles (shorter prompt, same meaning)."""
    props = {}
    for name, spec in (schema.get("properties") or {}).items():
        props[name] = {k: v for k, v in spec.items() if k != "title"}
    return {"properties": props, "required": schema.get("required", [])}


def render_result(tool: str, result: Any) -> str:  # noqa: ANN401
    """A read tool's result for the planner: ids, titles, dates, XML-escaped."""
    tag = f"<result tool={quoteattr(tool)}>"
    rows: list[str] = []
    if isinstance(result, dict):
        for m in result.get("meetings", []):
            rows.append(
                f"<meeting id={quoteattr(m['id'])} date={quoteattr(m['date'])} "
                f"type={quoteattr(m['type'])} mine={quoteattr('yes' if m['owner'] else 'no')} "
                f"recording_open={quoteattr('yes' if m['recording_open'] else 'no')}>"
                f"{escape(m['title'])}</meeting>"
            )
        for p in result.get("people", []):
            you = ' you="yes"' if p["you"] else ""
            rows.append(f"<person id={quoteattr(p['id'])}{you}>{escape(p['name'])}</person>")
        for a in result.get("action_points", []):
            rows.append(
                f"<action_point id={quoteattr(a['id'])} status={quoteattr(a['status'])} "
                f"meeting={quoteattr(a['meeting_id'])} "
                f"mine={quoteattr('yes' if a['my_assignee_id'] else 'no')}>"
                f"{escape(a['title'])}</action_point>"
            )
        for s in result.get("steps", []):
            rows.append(
                f"<step id={quoteattr(s['step'])} done={quoteattr('yes' if s['done'] else 'no')}"
                f" assistant_can={quoteattr(s.get('assistant_can') or '')}>"
                f"{escape(s['title'])}{escape(' (' + s['detail'] + ')') if s.get('detail') else ''}"
                "</step>"
            )
    if not rows:
        rows.append("<none/>")
    return tag + "".join(rows) + "</result>"


def shown_meetings(result: Any) -> dict[str, ContextItem]:  # noqa: ANN401
    """The meetings and action points a result shows the planner (ids only)."""
    items: dict[str, ContextItem] = {}
    if isinstance(result, dict):
        for m in result.get("meetings", []):
            items[m["id"]] = ContextItem(source="conversation", id=m["id"], ref=m["id"])
        for a in result.get("action_points", []):
            items[a["id"]] = ContextItem(source="action_point", id=a["id"], ref=a["id"])
    return items


def stored_result(result: Any) -> dict[str, Any] | None:  # noqa: ANN401
    """What the message keeps of a read result: ids and links, no titles or names
    (those are looked up when the chat is read, with access checked again)."""
    if not isinstance(result, dict):
        return None
    keep: dict[str, Any] = {}
    if "navigate" in result:
        keep["navigate"] = result["navigate"]
    if "meetings" in result:
        keep["meetings"] = [m["id"] for m in result["meetings"]]
    if "people" in result:
        keep["people"] = [p["id"] for p in result["people"]]
    if "action_points" in result:
        keep["action_points"] = [a["id"] for a in result["action_points"]]
    if "steps" in result:
        keep["steps"] = result["steps"]  # counts and links only
    return keep


def actions_this_hour(db: Session, user_id: uuid.UUID) -> int:
    since = datetime.now(UTC) - timedelta(hours=1)
    return (
        db.scalar(
            select(func.count()).where(
                ToolApproval.requested_for == user_id, ToolApproval.created_at > since
            )
        )
        or 0
    )


class AssistantAgent:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        gateway: LLMGateway,
        registry: ToolRegistry = REGISTRY,
        limits: AgentLimits | None = None,
        actions_per_hour: int | None = None,
    ) -> None:
        self._sessions = sessions
        self._gateway = gateway
        self._registry = registry
        self._limits = limits
        self._help = HelpAgent(sessions, gateway, registry, limits)
        self._per_hour = actions_per_hour or get_settings().assistant_actions_per_user_per_hour

    def answer(
        self,
        user_id: uuid.UUID,
        question: str,
        *,
        page: str | None = None,
        earlier: list[tuple[str, str]] | None = None,
        today: str | None = None,
    ) -> ActResult:
        try:
            session = AgentSession.start(
                self._sessions,
                self._gateway,
                user_id=user_id,
                purpose="assistant",
                goal=question,
                registry=self._registry,
                limits=self._limits,
            )
        except AgentStopped as stop:
            return ActResult(MessageStatus.STOPPED, error=stop.message)
        result = ActResult(MessageStatus.UNKNOWN, run_id=session.run_id)
        try:
            self._run(session, question, page, earlier or [], today, result)
        except AgentStopped as stop:
            result.status, result.error = MessageStatus.STOPPED, stop.message
            return result
        except CloudNotAllowedLLMError as exc:
            # A meeting it found may not go to the cloud model and no on-prem model is
            # set up here: nothing was sent; the person is told it could not answer.
            session.finish(error=f"{type(exc).__name__}: {exc}")
            result.status, result.error = MessageStatus.FAILED, "cloud model not allowed"
            return result
        except Exception as exc:
            session.finish(error=f"{type(exc).__name__}: {exc}")
            raise
        session.finish()
        return result

    def _run(
        self,
        session: AgentSession,
        question: str,
        page: str | None,
        earlier: list[tuple[str, str]],
        today: str | None,
        result: ActResult,
    ) -> None:
        with self._sessions() as db:
            user = db.get(User, session.user_id)
            assert user is not None
            role = user.role.value
            tools = tools_for(db, user, self._registry)
        offered = {t.name: t for t in tools}
        person = f"role: {role}; today: {today or datetime.now(UTC).date().isoformat()}"
        observed: list[str] = []
        # Meetings whose titles the planner sees (find results): named to the gateway,
        # so its cloud guard applies (rule 1), as for any call carrying meeting content.
        named: dict[str, ContextItem] = {}
        for _ in range(MAX_ROUNDS):
            reply = session.complete(
                get_prompt(*ACT_PROMPT).render(
                    question=escape(question),
                    person=escape(person),
                    current_page=escape(page or "unknown"),
                    tools=render_tools(tools),
                    results="\n".join(observed),
                    earlier="\n".join(
                        f"<turn who={quoteattr(who)}>{escape(text)}</turn>" for who, text in earlier
                    ),
                ),
                purpose="assistant.act",
                context=list(named.values()),
            )
            plan = parse_plan(reply.text)
            result.mode = plan.mode
            if plan.mode == "help":
                helped = self._help.help_in(session, question, page, earlier)
                result.status, result.items = helped.status, helped.items
                result.follow_up, result.shown = helped.follow_up, helped.shown
                result.dropped += helped.dropped
                return
            if plan.say:
                result.say = plan.say
            if plan.mode in ("ask", "refuse") or not plan.calls:
                result.status = (
                    MessageStatus.ANSWERED
                    if result.say or result.actions
                    else MessageStatus.UNKNOWN
                )
                return
            fed: list[str] = []
            ends = False
            for name, arguments in plan.calls:
                action = self._call(session, reply, offered, name, arguments)
                result.actions.append(action)
                meta = acts.META.get(name)
                if action["status"] == "done" and meta is not None and meta.feeds_back:
                    raw = action.pop("_raw")
                    fed.append(render_result(name, raw))
                    named.update(shown_meetings(raw))
                action.pop("_raw", None)
                if action["status"] == "refused" and name in acts.META:
                    why = quoteattr(action["error"] or "")
                    fed.append(f"<result tool={quoteattr(name)} refused={why}/>")
                if meta is None or meta.ends_turn or action["risk"] != RiskLevel.READ.value:
                    ends = True
            result.status = MessageStatus.ANSWERED
            if ends or not fed:
                return
            observed += fed
        result.status = (
            MessageStatus.ANSWERED if result.actions or result.say else MessageStatus.UNKNOWN
        )

    def _call(
        self,
        session: AgentSession,
        reply: Any,  # noqa: ANN401
        offered: dict[str, Tool],
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        action: dict[str, Any] = {
            "tool": name,
            "risk": offered[name].risk.value if name in offered else "unknown",
            "arguments": arguments,
            "status": "refused",
            "approval_id": None,
            "error": None,
            "result": None,
        }
        if name not in offered:
            # Not an assistant tool, an admin tool for a member, or switched off.
            action["error"] = "that is not something I can do for you"
            return action
        tool = offered[name]
        if name == "delete_meeting":
            # Only the person types the title, on the confirmation card.
            arguments = {k: v for k, v in arguments.items() if k != "confirm_title"}
            action["arguments"] = arguments
        if tool.risk != RiskLevel.READ:
            with self._sessions() as db:
                if actions_this_hour(db, session.user_id) >= self._per_hour:
                    action["error"] = "too many changes asked for this hour; try again later"
                    return action
        done = session.call_tool(name, arguments, decided_by=reply)
        if done.status == StepStatus.AWAITING_APPROVAL:
            action["status"] = "awaiting_confirmation"
            action["approval_id"] = str(done.approval_id)
        elif done.status == StepStatus.OK:
            action["status"] = "done"
            action["result"] = stored_result(done.result)
            action["_raw"] = done.result
        else:
            refused = done.status == StepStatus.REFUSED or (done.error or "").startswith(
                "ActionRefused"
            )
            action["status"] = "refused" if refused else "error"
            action["error"] = plain_error(done.error)
        return action


def plain_error(error: str | None) -> str:
    """The reason a person can read: the app's own refusal, else a general line."""
    if not error:
        return "it did not work"
    if error.startswith("ActionRefused: "):
        return error.removeprefix("ActionRefused: ")
    if error.startswith("invalid arguments"):
        return "I could not understand the details; please say it another way"
    if "switched off" in error:
        return "an administrator has switched this off"
    return "it did not work this time"
