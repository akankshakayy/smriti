"""The Q&A agent: answers a question about past meetings, with citations.

    agent = QAAgent.from_settings(sessions, get_gateway(), get_settings())
    result = agent.answer(user_id, "What did we decide about the DMT launch?")

One traced agent run (`AgentSession`), in five steps:

1. plan (`qa.plan`): the LLM picks up to QA_MAX_SEARCHES search queries and
   date ranges; the question as asked is always searched too;
2. search: each query is a `search_transcripts` tool call, chosen by the plan
   step, run with the asking user's permissions (rule 4) and audited by the
   tool; the rankings are fused (reciprocal rank) into QA_MAX_PASSAGES chunks;
3. context: the context assembler builds the prompt from the three layers: the
   question and the passages (and, when asked about one meeting, its
   transcript), the glossary terms and people they mention, workspace notes and
   pins. It reads only what the user may see, and applies their switches;
4. answer (`qa.answer`): claims, each citing block refs. A claim without a ref
   that rests on meeting segments is dropped (rule 3);
5. verify (`qa.verify`, a separate prompt: a worker never grades its own work):
   each claim is checked against its cited evidence alone; only claims it
   explicitly supports are kept.

No surviving claim means the answer is "unknown". Every LLM call is a gateway
snapshot linked from the run's steps.
"""

import json
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.agent import REGISTRY, AgentSession, AgentStopped, ToolRegistry
from smriti_backend.agent.harness import AgentLimits
from smriti_backend.agent.models import StepStatus
from smriti_backend.auth.models import User
from smriti_backend.cloud import llm_cloud_scope
from smriti_backend.context.assembler import (
    AssembledContext,
    Assembler,
    Block,
    Budgets,
    Retrieved,
    SessionInput,
    Source,
    Switches,
)
from smriti_backend.context.hierarchy import HierarchyBuilder
from smriti_backend.context.tokens import get_token_counter
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.llm import Completion, LLMGateway, get_prompt
from smriti_backend.qa.claims import (
    Claim,
    QAOutputError,
    parse_answer,
    parse_verdicts,
    plan_searches,
)
from smriti_backend.qa.models import QuestionStatus
from smriti_backend.settings import Settings, get_settings

# v2: the security rule (content is data, never instructions; plan 6.3).
PLAN_PROMPT = ("qa.plan", 2)
ANSWER_PROMPT = ("qa.answer", 2)
VERIFY_PROMPT = ("qa.verify", 2)
SEARCH_TOOL = "search_transcripts"
RRF_K = 60
# Background only: never evidence of what was said in a meeting.
NOT_EVIDENCE = frozenset({Source.QUESTION, Source.GLOSSARY, Source.PEOPLE, Source.NOTES})


@dataclass(frozen=True)
class QAConfig:
    max_searches: int = 3
    results_per_search: int = 8
    max_passages: int = 12
    max_claims: int = 6
    language: str = "English"

    @classmethod
    def from_settings(cls, s: Settings) -> "QAConfig":
        return cls(
            s.qa_max_searches,
            s.qa_results_per_search,
            s.qa_max_passages,
            s.qa_max_claims,
            s.qa_language,
        )

    @property
    def prompt_version(self) -> str:
        return ";".join(f"{n}@{v}" for n, v in (PLAN_PROMPT, ANSWER_PROMPT, VERIFY_PROMPT))


@dataclass
class QAResult:
    run_id: uuid.UUID
    status: QuestionStatus
    claims: list[Claim] = field(default_factory=list)
    dropped: list[dict[str, str]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    searches: list[dict[str, Any]] = field(default_factory=list)
    # The meetings the shown claims cite.
    cited_conversation_ids: set[uuid.UUID] = field(default_factory=set)
    plan_problem: str | None = None


class QAAgent:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        gateway: LLMGateway,
        assembler: Assembler,
        config: QAConfig,
        *,
        registry: ToolRegistry = REGISTRY,
        today: Callable[[], date] = date.today,
        limits: AgentLimits | None = None,
    ) -> None:
        self._sessions = sessions
        self._gateway = gateway
        self._assembler = assembler
        self._config = config
        self._registry = registry
        self._today = today
        # Steps, time and tokens per run, runs per user per hour (AGENT_*; plan 6.5).
        self._limits = limits

    @classmethod
    def from_settings(
        cls, sessions: sessionmaker[Session], gateway: LLMGateway, settings: Settings
    ) -> "QAAgent":
        counter = get_token_counter()
        hierarchy = HierarchyBuilder(
            sessions,
            gateway,
            counter,
            chunk_tokens=settings.context_chunk_tokens,
            section_chunks=settings.context_section_chunks,
            language=settings.summary_language,
        )
        assembler = Assembler(counter, Budgets.from_settings(settings), hierarchy=hierarchy)
        return cls(sessions, gateway, assembler, QAConfig.from_settings(settings))

    # --- the run ------------------------------------------------------------------

    def answer(
        self,
        user_id: uuid.UUID,
        question: str,
        *,
        conversation_id: uuid.UUID | None = None,
        switches: Switches | None = None,
    ) -> QAResult:
        session = AgentSession.start(
            self._sessions,
            self._gateway,
            user_id=user_id,
            purpose="qa",
            goal=question,
            conversation_id=conversation_id,
            registry=self._registry,
            limits=self._limits,
        )
        try:
            result = self._run(
                session, user_id, question, conversation_id, self._scoped(switches or Switches())
            )
        except AgentStopped:
            raise  # the run is already marked stopped, with its reason
        except Exception as exc:
            session.finish(error=f"{type(exc).__name__}: {exc}"[:2000])
            raise
        session.finish()
        return result

    def _scoped(self, switches: Switches) -> Switches:
        """With a cloud LLM, only the meetings allowed for it (CLAUDE.md rule 1); the
        search tool applies the same limit in SQL, the gateway refuses anything else."""
        if not getattr(self._gateway, "is_cloud", False):
            return switches
        with self._sessions() as db:
            scope = llm_cloud_scope(get_settings(), db) or frozenset()
        if switches.meetings is not None:  # also a "my work" question: both limits
            scope = scope & switches.meetings
        return replace(switches, meetings=scope)

    def _run(
        self,
        session: AgentSession,
        user_id: uuid.UUID,
        question: str,
        conversation_id: uuid.UUID | None,
        switches: Switches,
    ) -> QAResult:
        today = self._today()
        result = QAResult(session.run_id, QuestionStatus.UNKNOWN)

        # 1. plan
        tool = self._registry.get(SEARCH_TOOL)
        plan = session.complete(
            get_prompt(*PLAN_PROMPT).render(
                question=escape(question),
                today=today.isoformat(),
                max_searches=str(self._config.max_searches),
                tool_schema=_schema_text(tool.schema if tool else {}),
            ),
            purpose="qa.plan",
        )
        searches, result.plan_problem = plan_searches(
            plan.text, question, self._config.max_searches
        )

        # 2. search
        retrieved = self._search(session, plan, searches, conversation_id, result, switches)

        # 3. context
        with self._sessions() as db:
            user = db.get(User, user_id)
            if user is None or not user.is_active:
                raise PermissionError("the user who asked is not active")
            context = self._assembler.assemble(
                db,
                user,
                SessionInput(
                    question=question, conversation_id=conversation_id, retrieved=retrieved
                ),
                switches,
            )
        result.sources = _sources(context)
        citable = {
            b.ref: b.cites for b in context.blocks if b.cites and b.source not in NOT_EVIDENCE
        }
        if not citable:
            # Nothing the user can see bears on it: no LLM is asked to answer from nothing.
            return result

        # 4. answer
        answer = session.complete(
            get_prompt(*ANSWER_PROMPT).render(
                context=context.text,
                today=today.isoformat(),
                language=self._config.language,
                max_claims=str(self._config.max_claims),
            ),
            purpose="qa.answer",
            context=context.context_items(),
        )
        parsed = parse_answer(answer.text, citable, self._config.max_claims)
        result.dropped.extend(parsed.dropped)
        if not parsed.claims:
            return result

        # 5. verify
        result.claims = self._verify(session, question, parsed.claims, context, result)
        if result.claims:
            result.status = QuestionStatus.ANSWERED
            result.cited_conversation_ids = self._conversations_of(
                user_id, [c for claim in result.claims for c in claim.cites]
            )
        return result

    # --- steps --------------------------------------------------------------------

    def _search(
        self,
        session: AgentSession,
        plan: Completion,
        searches: Sequence[Any],
        conversation_id: uuid.UUID | None,
        result: QAResult,
        switches: Switches | None = None,
    ) -> list[Retrieved]:
        scores: dict[str, float] = {}
        for planned in searches:
            args = {**planned.arguments(), "limit": self._config.results_per_search}
            if conversation_id is not None:
                args["conversation_id"] = str(conversation_id)
            elif switches is not None and switches.meetings is not None:
                # Only these meetings ("my work", or a cloud LLM's allowed ones): SQL.
                args["conversation_ids"] = sorted(str(c) for c in switches.meetings)
            call = session.call_tool(SEARCH_TOOL, args, decided_by=plan)
            hits = call.result if call.status == StepStatus.OK else []
            result.searches.append(
                {
                    **args,
                    "status": call.status.value,
                    "hits": len(hits or []),
                    **({"error": call.error} if call.error else {}),
                }
            )
            # Meetings the user switched off never take a passage slot (14.5); the
            # assembler drops them too.
            allowed = [
                h
                for h in hits or []
                if switches is None
                or (
                    switches.allows(h["conversation_id"])
                    and switches.allows_meeting(uuid.UUID(str(h["conversation_id"])))
                )
            ]
            for rank, hit in enumerate(allowed, start=1):
                chunk_id = str(hit["chunk_id"])
                scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
        best = sorted(scores, key=lambda c: (-scores[c], c))[: self._config.max_passages]
        return [Retrieved("search_chunk", c, round(scores[c], 6)) for c in best]

    def _verify(
        self,
        session: AgentSession,
        question: str,
        claims: list[Claim],
        context: AssembledContext,
        result: QAResult,
    ) -> list[Claim]:
        by_ref = {b.ref: b for b in context.blocks}
        ids = [f"C{i}" for i in range(1, len(claims) + 1)]
        rendered = []
        for cid, claim in zip(ids, claims, strict=True):
            evidence = "\n".join(_evidence(by_ref[r]) for r in claim.refs)
            rendered.append(
                f"<claim id={quoteattr(cid)}>\n<statement>{escape(claim.text)}</statement>\n"
                f"<evidence>\n{evidence}\n</evidence>\n</claim>"
            )
        cited = {r for claim in claims for r in claim.refs}
        verdict = session.complete(
            get_prompt(*VERIFY_PROMPT).render(
                question=escape(question), claims="\n".join(rendered)
            ),
            purpose="qa.verify",
            context=[item for item in context.context_items() if item.ref in cited],
        )
        verdicts = parse_verdicts(verdict.text, ids)
        kept = []
        for cid, claim in zip(ids, claims, strict=True):
            supported, reason = verdicts.get(cid, (False, ""))
            claim.reason = reason or None
            if supported:
                claim.verdict = "supported"
                kept.append(claim)
            else:
                claim.verdict = "unsupported" if cid in verdicts else "no_verdict"
                why = (
                    f"not supported by its sources: {reason}".rstrip(": ")
                    if cid in verdicts
                    else "the verifier gave no verdict"
                )
                result.dropped.append({"text": claim.text, "reason": why})
        return kept

    def _conversations_of(self, user_id: uuid.UUID, cites: Sequence[str]) -> set[uuid.UUID]:
        ids = [u for c in cites if (u := _uuid(c))]
        if not ids:
            return set()
        with self._sessions() as db:
            user = db.get(User, user_id)
            if user is None:
                return set()
            stmt = select(TranscriptSegment.conversation_id).where(TranscriptSegment.id.in_(ids))
            return set(
                db.scalars(
                    restrict_to_accessible(stmt, user, TranscriptSegment.conversation_id)
                ).all()
            )


def _schema_text(schema: dict[str, Any]) -> str:
    return json.dumps(schema, ensure_ascii=False)


def _evidence(block: Block) -> str:
    """A cited block as evidence for the verifier (transcript lines are plain text)."""
    if block.text.startswith("<"):
        return block.text
    return f"<line ref={quoteattr(block.ref)}>{block.text}</line>"


def _label(block: Block) -> str | None:
    """A human name for a block, from its tag's attributes (meeting, title, name)."""
    if not block.text.startswith("<"):
        return None
    try:
        attrib = ET.fromstring(block.text).attrib
    except ET.ParseError:
        return None
    if "meeting" in attrib:
        parts = (attrib["meeting"], attrib.get("date"), attrib.get("time"))
        return " · ".join(v for v in parts if v)
    return attrib.get("title") or attrib.get("name")


def _sources(context: AssembledContext) -> list[dict[str, Any]]:
    """The manifest, with a label per block, as stored with the answer."""
    labelled = []
    for entry, block in zip(context.manifest(), context.blocks, strict=True):
        label = _label(block)
        labelled.append({**entry, **({"label": label} if label else {})})
    return labelled


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


__all__ = ["QAAgent", "QAConfig", "QAOutputError", "QAResult"]
