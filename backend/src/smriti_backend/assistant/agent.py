"""The Smriti Assistant's help agent (plan 11.7): explains the app from the app guide.

One traced agent run (`AgentSession`, purpose `assistant`):

1. find: the `search_app_guide` read tool finds the guide sections for the question
   and the page the person is on (admin sections only for admins);
2. answer (`assistant.help`): short items, each citing guide section ids; an item
   citing no shown section is dropped;
3. verify (`assistant.verify`, a separate prompt: a worker never grades its own
   work): each item against its cited sections alone; only explicit support keeps it.

Nothing left is "unknown" (the guide does not say). The question is data to the LLM
(security rule; XML-escaped). No meeting content is read: help needs none.
"""

import json
import uuid
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.agent import REGISTRY, AgentSession, AgentStopped, ToolRegistry
from smriti_backend.agent.harness import AgentLimits
from smriti_backend.agent.models import StepStatus
from smriti_backend.assistant import guide
from smriti_backend.assistant.models import AssistantMessage, MessageStatus
from smriti_backend.auth.models import Role, User
from smriti_backend.guardrails.output import (
    AssistantReply,
    OutputSchemaError,
    check_schema,
    scrub_text,
)
from smriti_backend.llm import ContextItem, LLMGateway, get_prompt
from smriti_backend.qa.claims import QAOutputError, parse_object, parse_verdicts

HELP_PROMPT = ("assistant.help", 1)
VERIFY_PROMPT = ("assistant.verify", 1)
GUIDE_TOOL = "search_app_guide"
MAX_ITEMS = 6
EARLIER_TURNS = 4


class AssistantOutputError(Exception):
    """The LLM's reply could not be read."""


@dataclass
class Item:
    text: str
    sections: list[str]
    verdict: str | None = None
    reason: str | None = None


@dataclass
class HelpResult:
    status: MessageStatus
    items: list[Item] = field(default_factory=list)
    follow_up: str | None = None
    shown: list[str] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    run_id: uuid.UUID | None = None
    error: str | None = None


def render_section(s: guide.Section) -> str:
    return (
        f"<section id={quoteattr(s.id)}>\n<title>{escape(s.title)}</title>\n"
        f"<page>{escape(s.route)}</page>\n<who>{escape(guide.WHO_TEXT[s.who])}</who>\n"
        f"<text>{escape(s.body)}</text>\n</section>"
    )


def parse_items(
    reply: str, shown: set[str], limit: int
) -> tuple[list[Item], str, list[dict[str, Any]]]:
    """Items citing shown sections; the rest dropped with a reason."""
    try:
        data = parse_object(reply)
        check_schema(AssistantReply, data)  # plan 6.4
    except (QAOutputError, OutputSchemaError) as exc:
        raise AssistantOutputError(str(exc)) from exc
    items: list[Item] = []
    dropped: list[dict[str, Any]] = []
    for entry in data.get("answer") or []:
        if not isinstance(entry, dict):
            continue
        text = " ".join(str(entry.get("text") or "").split())
        refs = entry.get("sections") or entry.get("citations") or []
        if isinstance(refs, str):
            refs = [refs]
        ids = list(dict.fromkeys(str(r).strip() for r in refs if str(r).strip() in shown))
        if not text:
            continue
        if not ids:
            dropped.append({"text": text, "reason": "cites no guide section it was shown"})
            continue
        items.append(Item(text=text, sections=ids))
    follow = " ".join(str(data.get("follow_up") or "").split())[:300]
    return items[:limit], follow, dropped


class HelpAgent:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        gateway: LLMGateway,
        registry: ToolRegistry = REGISTRY,
        limits: AgentLimits | None = None,
    ) -> None:
        self._sessions = sessions
        self._gateway = gateway
        self._registry = registry
        self._limits = limits

    def answer(
        self,
        user_id: uuid.UUID,
        question: str,
        *,
        page: str | None = None,
        earlier: list[tuple[str, str]] | None = None,
    ) -> HelpResult:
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
            return HelpResult(MessageStatus.STOPPED, error=stop.message)
        result = HelpResult(MessageStatus.UNKNOWN, run_id=session.run_id)
        try:
            self._run(session, question, page, earlier or [], result)
        except AgentStopped as stop:
            result.status, result.error = MessageStatus.STOPPED, stop.message
            return result
        except Exception as exc:
            session.finish(error=f"{type(exc).__name__}: {exc}")
            raise
        session.finish()
        return result

    def help_in(
        self,
        session: AgentSession,
        question: str,
        page: str | None,
        earlier: list[tuple[str, str]],
    ) -> HelpResult:
        """The help steps inside another agent's run (the acting assistant, 11.8)."""
        result = HelpResult(MessageStatus.UNKNOWN, run_id=session.run_id)
        self._run(session, question, page, earlier, result)
        return result

    def _run(
        self,
        session: AgentSession,
        question: str,
        page: str | None,
        earlier: list[tuple[str, str]],
        result: HelpResult,
    ) -> None:
        found = session.call_tool(
            GUIDE_TOOL, {"query": question[:500], "page": page}, decided_by=None
        )
        if found.status != StepStatus.OK or not isinstance(found.result, dict):
            raise AssistantOutputError(f"guide search failed: {found.error}")
        ids = [str(i) for i in found.result.get("sections", [])]
        known = guide.by_id()
        shown = [known[i] for i in ids if i in known]
        result.shown = [s.id for s in shown]
        if not shown:
            return
        with self._sessions() as db:
            user = db.get(User, session.user_id)
            is_admin = user is not None and user.role == Role.ADMIN
        here = guide.page_section(page, is_admin=is_admin)
        current = (
            f"{escape(page)} (section {here.id})" if page and here else escape(page or "unknown")
        )
        context = [ContextItem(source="app_guide_section", id=s.id, ref=s.id) for s in shown]
        reply = session.complete(
            get_prompt(*HELP_PROMPT).render(
                question=escape(question),
                current_page=current,
                guide="\n".join(render_section(s) for s in shown),
                earlier="\n".join(
                    f"<turn who={quoteattr(who)}>{escape(text)}</turn>" for who, text in earlier
                ),
                max_items=str(MAX_ITEMS),
            ),
            purpose="assistant.help",
            context=context,
        )
        items, follow, dropped = parse_items(reply.text, set(result.shown), MAX_ITEMS)
        result.dropped += dropped
        result.follow_up = follow or None
        if not items:
            return
        kept = self._verify(session, question, items, known, context, result)
        result.items = kept
        result.status = MessageStatus.ANSWERED if kept else MessageStatus.UNKNOWN
        if not kept:
            result.follow_up = None

    def _verify(
        self,
        session: AgentSession,
        question: str,
        items: list[Item],
        known: dict[str, guide.Section],
        context: list[ContextItem],
        result: HelpResult,
    ) -> list[Item]:
        ids = [f"C{i}" for i in range(1, len(items) + 1)]
        claims = "\n".join(
            f"<claim id={quoteattr(cid)}>\n<statement>{escape(item.text)}</statement>\n"
            f"<evidence>\n{chr(10).join(render_section(known[s]) for s in item.sections)}\n"
            "</evidence>\n</claim>"
            for cid, item in zip(ids, items, strict=True)
        )
        cited = {s for item in items for s in item.sections}
        reply = session.complete(
            get_prompt(*VERIFY_PROMPT).render(question=escape(question), claims=claims),
            purpose="assistant.verify",
            context=[c for c in context if c.id in cited],
        )
        try:
            verdicts = parse_verdicts(reply.text, ids)
        except QAOutputError as exc:
            raise AssistantOutputError(str(exc)) from exc
        kept = []
        for cid, item in zip(ids, items, strict=True):
            supported, reason = verdicts.get(cid, (False, ""))
            item.reason = reason or None
            if supported:
                item.verdict = "supported"
                kept.append(item)
            else:
                item.verdict = "unsupported" if cid in verdicts else "no_verdict"
                result.dropped.append(
                    {
                        "text": item.text,
                        "reason": "not supported by the guide"
                        if cid in verdicts
                        else "the verifier gave no verdict",
                    }
                )
        return kept


def earlier_turns(db: Session, message: AssistantMessage) -> list[tuple[str, str]]:
    """The last few turns of the same chat before this message (the person's own)."""
    rows = db.scalars(
        select(AssistantMessage)
        .where(
            AssistantMessage.thread_id == message.thread_id,
            AssistantMessage.user_id == message.user_id,
            AssistantMessage.created_at < message.created_at,
        )
        .order_by(AssistantMessage.created_at.desc())
        .limit(EARLIER_TURNS)
    ).all()
    turns: list[tuple[str, str]] = []
    for row in reversed(rows):
        turns.append(("person", row.text[:500]))
        said = [a["text"] for a in row.answer or []]
        if row.say:
            said.append(row.say)
        for act in row.actions or []:
            said.append(_did(act))
        if said:
            turns.append(("assistant", " ".join(said)[:800]))
    return turns


def _did(act: dict[str, Any]) -> str:
    """One earlier action, ids only (the planner may use them for "yes, that one")."""
    found = act.get("result") or {}
    ids = ", ".join(
        f"{kind[:-1]} {i}"
        for kind in ("meetings", "people", "action_points")
        for i in found.get(kind, [])
    )
    args = json.dumps(act.get("arguments") or {}, ensure_ascii=False)[:200]
    line = f"[{act.get('tool')} {args}: {act.get('status')}]"
    return f"{line} found: {ids}" if ids else line


def run_message(message_id: uuid.UUID, sessions: sessionmaker[Session], agent: Any) -> None:  # noqa: ANN401
    """Answer one stored message and write the result (idempotent: a message that is
    no longer pending is left alone)."""
    with sessions() as db:
        message = db.get(AssistantMessage, message_id)
        if message is None or message.status != MessageStatus.PENDING:
            return
        user_id, text, page = message.user_id, message.text, message.page
        earlier = earlier_turns(db, message)
    try:
        result = agent.answer(user_id, text, page=page, earlier=earlier)
    except AssistantOutputError as exc:
        result = HelpResult(MessageStatus.FAILED, error=str(exc)[:500])
    with sessions.begin() as db:
        message = db.get(AssistantMessage, message_id, with_for_update=True)
        if message is None or message.status != MessageStatus.PENDING:
            return
        known = guide.by_id()
        message.status = result.status
        message.answer = [
            {
                "text": scrub_text(item.text)[0],
                "sections": [
                    {"id": s, "title": known[s].title, "link": guide.link_for(known[s], page)}
                    for s in item.sections
                ],
                "verdict": item.verdict,
            }
            for item in result.items
        ]
        message.follow_up = scrub_text(result.follow_up)[0] if result.follow_up else None
        message.dropped = result.dropped
        message.shown = result.shown
        message.mode = getattr(result, "mode", "help")
        say = getattr(result, "say", None)
        message.say = scrub_text(say)[0] if say else None
        message.actions = getattr(result, "actions", None) or None
        message.run_id = result.run_id
        message.error = result.error
        message.finished_at = func.now()
