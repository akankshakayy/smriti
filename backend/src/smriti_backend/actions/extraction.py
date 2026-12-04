"""Extracting action points from a meeting (plan 10.3), run by the worker's
`extract_actions` stage after `summarize`.

1. The current version's **redacted** lines (`load_transcript`, as the meeting's
   owner), numbered S1, S2, ... and XML-escaped, go to `actions.extract@1` through
   the gateway, in parts of SUMMARY_CHUNK_CHARS.
2. The reply is checked (schema, then each field):
   - an action point needs citations to real lines;
   - an assignee needs a name said in its cited lines, or the label of a cited
     speaker; anyone else is dropped;
   - a deadline must appear word for word in its cited lines, and is kept as said,
     with the quote; code resolves it to a date in IST (`actions.dates`);
   - a dependency must point to another action point of the same reply.
3. `actions.verify@1`, a separate evaluator, checks each proposal against its
   cited lines alone. Unsupported proposals are dropped.
4. Everything is stored in one transaction: the action points (with the snapshot
   that created them), their origin mention, assignees, stated deadlines and
   dependencies, plus an `action_extractions` record of the snapshots and of what
   was dropped and why. There is one extraction per transcript version, so a
   retried job is a no-op.

Assignment (plan 10.4) and default deadlines (plan 10.5) build on this:
`assign` decides who an assignee is, and `default_deadline` hooks in after.
"""

import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from xml.sax.saxutils import escape, quoteattr
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.dates import resolve_deadline
from smriti_backend.actions.models import (
    Acceptance,
    ActionExtraction,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
    ActionPointMention,
    DeadlineSource,
)
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.context import compact
from smriti_backend.context.compact import CompactLine, compact_transcript
from smriti_backend.context.relevance import mentions, normalize
from smriti_backend.context.transcript import TranscriptLine, load_transcript
from smriti_backend.conversations.models import Conversation
from smriti_backend.guardrails.output import OutputSchemaError, check_schema, scrub_text
from smriti_backend.home.preferences import organization_language
from smriti_backend.jobs import JobQueue
from smriti_backend.llm import ContextItem, LLMGateway, get_prompt
from smriti_backend.qa.claims import QAOutputError, parse_object, parse_verdicts
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)

# v2: neutral placeholders; v1's realistic example was copied by the model (Fix A).
EXTRACT_PROMPT = ("actions.extract", 4)  # v3 on the compact transcript (10.34)
VERIFY_PROMPT = ("actions.verify", 2)
PROMPT_VERSION = ";".join(f"{n}@{v}" for n, v in (EXTRACT_PROMPT, VERIFY_PROMPT))
MAX_TITLE = 500


class ActionsInputError(Exception):
    """The meeting cannot be processed as it stands; retrying will not help."""


class ActionsOutputError(Exception):
    """An LLM reply is unusable (worth a retry)."""


# --- the reply's shape (plan 6.4) ---------------------------------------------------


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="allow")


class _Assignee(_Lenient):
    name: Any = None
    speaker: Any = None
    citations: Any = None


class _Deadline(_Lenient):
    stated_as: Any = None
    citations: Any = None


class _Point(_Lenient):
    title: Any = None
    description: Any = None
    citations: Any = None
    assignees: list[_Assignee | Any] | None = None
    deadline: _Deadline | None | Any = None
    blocked_by: list[Any] | None = None


class ActionsReply(_Lenient):
    # {} means nothing to extract (a small model's way of saying "none").
    action_points: list[_Point | Any] = []


# --- candidates -----------------------------------------------------------------------


@dataclass
class Line:
    ref: str
    line: TranscriptLine

    def render(self) -> str:
        return self.line.render(self.ref)

    def compact(self) -> CompactLine:
        return CompactLine(self.ref, self.line.speaker_label, self.line.source, self.line.text)


@dataclass
class ProposedAssignee:
    name: str | None
    speaker: str | None
    refs: list[str]


@dataclass
class Candidate:
    title: str
    description: str | None
    refs: list[str]
    assignees: list[ProposedAssignee]
    deadline: tuple[str, list[str]] | None
    blocked_by: list[tuple[int, list[str]]]
    snapshot_id: uuid.UUID
    index: int = 0  # position across all parts
    verdict: str | None = None


@dataclass
class Log:
    calls: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)

    def drop(self, what: str, why: str, **details: Any) -> None:  # noqa: ANN401
        self.dropped.append({"what": what, "why": why, **details})


def _refs(value: object, known: set[str]) -> list[str]:
    if isinstance(value, str | int) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for ref in value:
        for part in str(ref).replace(",", " ").split():
            key = part.strip().strip("[]").upper()
            if key.isdigit():
                key = f"S{key}"
            if key in known and key not in out:
                out.append(key)
    return out


def _text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())[:limit]
    return text or None


def _folded(text: str) -> str:
    return " ".join(normalize(text).basic)


def said_in(phrase: str, lines: Sequence[Line]) -> Line | None:
    """The first line that says `phrase` (case, punctuation and nukta ignored)."""
    target = _folded(phrase)
    if not target:
        return None
    return next((x for x in lines if target in _folded(x.line.text)), None)


def name_in(name: str, lines: Sequence[Line]) -> bool:
    """`name` is said in these lines (across Devanagari and Roman spellings)."""
    return any(mentions(normalize(x.line.text), [name]) for x in lines)


def parse_reply(
    reply: str, lines: Sequence[Line], snapshot_id: uuid.UUID, log: Log, part: int
) -> list[Candidate]:
    try:
        data = parse_object(reply)
        check_schema(ActionsReply, data)
    except (QAOutputError, OutputSchemaError) as exc:
        raise ActionsOutputError(str(exc)) from exc
    by_ref = {x.ref: x for x in lines}
    known = set(by_ref)
    out: list[Candidate] = []
    for i, entry in enumerate(data.get("action_points") or []):
        if not isinstance(entry, dict):
            log.drop("action point", "not an object", part=part, index=i)
            continue
        title = _text(entry.get("title"), MAX_TITLE)
        refs = _refs(entry.get("citations"), known)
        if title is None or not refs:
            log.drop("action point", "no title or no citation to a real line", part=part,
                     title=title)  # fmt: skip
            continue
        assignees: list[ProposedAssignee] = []
        for a in entry.get("assignees") or []:
            if not isinstance(a, dict):
                continue
            a_refs = _refs(a.get("citations"), known) or refs
            assignees.append(
                ProposedAssignee(_text(a.get("name"), 200), _text(a.get("speaker"), 100), a_refs)
            )
        deadline = None
        d = entry.get("deadline")
        if isinstance(d, dict) and _text(d.get("stated_as"), 200):
            deadline = (
                _text(d.get("stated_as"), 200) or "",
                _refs(d.get("citations"), known) or refs,
            )
        blocked: list[tuple[int, list[str]]] = []
        for b in entry.get("blocked_by") or []:
            index = b.get("index") if isinstance(b, dict) else b
            if isinstance(index, int) and not isinstance(index, bool):
                b_refs = _refs(b.get("citations"), known) if isinstance(b, dict) else []
                blocked.append((index, b_refs or refs))
        out.append(
            Candidate(
                title,
                _text(entry.get("description"), 2000),
                refs,
                assignees,
                deadline,
                blocked,
                snapshot_id,
            )  # fmt: skip
        )
    return out


# --- the run --------------------------------------------------------------------------


def _chunks(lines: list[Line], max_chars: int) -> list[list[Line]]:
    """Parts of the compact transcript (10.34), cut as the summary cuts them."""
    return [
        [lines[i] for i in part] for part in compact.chunk([x.compact() for x in lines], max_chars)
    ]


def meeting_day(conversation: Conversation, zone: str) -> date:
    moment = conversation.recording_completed_at or conversation.created_at
    return moment.astimezone(ZoneInfo(zone)).date()


def propose(
    lines: list[Line],
    gateway: LLMGateway,
    conversation_id: uuid.UUID,
    day: date,
    language: str,
    max_chars: int,
    log: Log,
) -> list[Candidate]:
    candidates: list[Candidate] = []
    for part, chunk in enumerate(_chunks(lines, max_chars), start=1):
        prompt = get_prompt(*EXTRACT_PROMPT).render(
            transcript=compact_transcript(x.compact() for x in chunk),
            meeting_date=f"{day.isoformat()} ({day.strftime('%A')})",
            language=language,
        )
        completion = gateway.complete_json(
            prompt,
            purpose="actions.extract",
            conversation_id=conversation_id,
            context=[ContextItem("transcript_segment", x.line.segment_id, x.ref) for x in chunk],
        )
        log.calls.append(
            {"step": "extract", "part": part, "snapshot_id": str(completion.snapshot_id)}
        )
        found = parse_reply(completion.text, chunk, completion.snapshot_id, log, part)
        offset = len(candidates)
        for position, c in enumerate(found):
            c.index = offset + position
            c.blocked_by = [(offset + i, r) for i, r in c.blocked_by if 0 <= i < len(found)]
        candidates.extend(found)
    return candidates


def verify(
    candidates: list[Candidate],
    by_ref: dict[str, Line],
    gateway: LLMGateway,
    conversation_id: uuid.UUID,
    log: Log,
) -> list[Candidate]:
    if not candidates:
        return []
    ids = [f"A{i}" for i in range(1, len(candidates) + 1)]
    blocks, cited = [], set()
    for cid, c in zip(ids, candidates, strict=True):
        who = ", ".join(a.name or f"the speaker {a.speaker}" for a in c.assignees) or "nobody named"
        when = c.deadline[0] if c.deadline else "none said"
        deadline_refs = c.deadline[1] if c.deadline else []
        assignee_refs = [r for a in c.assignees for r in a.refs]
        refs = list(dict.fromkeys([*c.refs, *assignee_refs, *deadline_refs]))
        cited.update(refs)
        proposal = f"Task: {c.title}. Responsible: {who}. Deadline: {when}."
        evidence = "\n".join(
            f"<line ref={quoteattr(r)}>{escape(by_ref[r].render())}</line>" for r in refs
        )
        blocks.append(
            f"<action_point id={quoteattr(cid)}>\n"
            f"<proposal>{escape(proposal)}</proposal>\n"
            f"<evidence>\n{evidence}\n</evidence>\n</action_point>"
        )
    completion = gateway.complete_json(
        get_prompt(*VERIFY_PROMPT).render(action_points="\n".join(blocks)),
        purpose="actions.verify",
        conversation_id=conversation_id,
        context=[
            ContextItem("transcript_segment", by_ref[r].line.segment_id, r) for r in sorted(cited)
        ],
    )
    log.calls.append({"step": "verify", "snapshot_id": str(completion.snapshot_id)})
    try:
        verdicts = parse_verdicts(completion.text, ids)
    except QAOutputError as exc:
        raise ActionsOutputError(str(exc)) from exc
    kept = []
    for cid, c in zip(ids, candidates, strict=True):
        supported, reason = verdicts.get(cid, (False, "no verdict"))
        if supported:
            c.verdict = reason or "supported"
            kept.append(c)
        else:
            log.drop("action point", "not supported by its cited lines", title=c.title,
                     reason=reason)  # fmt: skip
    return kept


@dataclass(frozen=True)
class Assignment:
    display_name: str
    confirmed: bool
    user_id: uuid.UUID | None = None
    person_id: uuid.UUID | None = None
    speaker_label: str | None = None


AssignFn = Callable[[Session, Conversation, ProposedAssignee, Sequence[Line]], Assignment | None]


def assign(
    db: Session, conversation: Conversation, a: ProposedAssignee, cited: Sequence[Line]
) -> Assignment | None:
    """Who an assignee is: a name said in the cited lines (confirmed), else the label
    of a cited speaker (unconfirmed, pending), else nobody (dropped)."""
    if a.name and name_in(a.name, cited):
        return Assignment(a.name, True, speaker_label=None)
    labels = {x.line.speaker_label for x in cited if x.line.speaker_label}
    if a.speaker and a.speaker in labels:
        return Assignment(f"unconfirmed ({a.speaker})", False, speaker_label=a.speaker)
    return None


def extract_actions(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    gateway: LLMGateway,
    settings: Settings,
    *,
    assign_fn: AssignFn = assign,
    after_store: Callable[[Session, Conversation, list[ActionPoint], Log], None] | None = None,
    queue: JobQueue | None = None,
) -> int | None:
    """Extract and store the meeting's action points. Returns how many were stored,
    or None if this transcript version was already processed."""
    with sessions() as db:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None:
            raise ActionsInputError(f"conversation {conversation_id} not found")
        owner = db.get(User, conversation.owner_id)
        meeting = load_transcript(db, owner, conversation_id) if owner else None
        if meeting is None:
            raise ActionsInputError(f"conversation {conversation_id} has no transcript")
        if db.scalars(
            select(ActionExtraction.id).where(
                ActionExtraction.transcript_id == meeting.transcript_id
            )
        ).first():
            return None
        day = meeting_day(conversation, settings.local_timezone)
        # Action points are in the organization's language (10.18: English).
        language = organization_language(db, conversation_id) or settings.summary_language
    lines = [Line(f"S{i}", x) for i, x in enumerate(meeting.lines, start=1)]
    by_ref = {x.ref: x for x in lines}
    log = Log()
    proposals = propose(
        lines, gateway, conversation_id, day, language,
        settings.summary_chunk_chars, log,
    )  # fmt: skip
    kept = verify(proposals, by_ref, gateway, conversation_id, log)

    with sessions.begin() as db:
        conversation = db.get(Conversation, conversation_id)
        if (
            conversation is None
            or db.scalars(
                select(ActionExtraction.id).where(
                    ActionExtraction.transcript_id == meeting.transcript_id
                )
            ).first()
        ):
            return None  # deleted, or another run won the race
        stored: dict[int, ActionPoint] = {}
        for c in kept:
            seg = [by_ref[r].line.segment_id for r in c.refs]
            title, _ = scrub_text(c.title)  # no PII in what is stored (6.4)
            point = ActionPoint(
                title=title,
                description=scrub_text(c.description)[0] if c.description else None,
                origin_conversation_id=conversation_id,
                transcript_id=meeting.transcript_id,
                evidence_segment_ids=seg,
                snapshot_id=c.snapshot_id,
            )
            db.add(point)
            db.flush()
            stored[c.index] = point
            db.add(ActionPointMention(action_point_id=point.id, conversation_id=conversation_id,
                                      kind="origin", segment_ids=seg))  # fmt: skip
            for a in c.assignees:
                cited = [by_ref[r] for r in a.refs]
                who = assign_fn(db, conversation, a, cited)
                if who is None:
                    log.drop("assignee", "not named in, and not a speaker of, the cited lines",
                             title=c.title, name=a.name, speaker=a.speaker)  # fmt: skip
                    continue
                db.add(
                    ActionPointAssignee(
                        action_point_id=point.id, display_name=who.display_name,
                        confirmed=who.confirmed, user_id=who.user_id, person_id=who.person_id,
                        speaker_label=who.speaker_label or a.speaker,
                        evidence_segment_ids=[by_ref[r].line.segment_id for r in a.refs],
                    )
                )  # fmt: skip
            if c.deadline:
                stated, d_refs = c.deadline
                cited = [by_ref[r] for r in d_refs] + [by_ref[r] for r in c.refs]
                line = said_in(stated, cited)
                if line is None:
                    log.drop(
                        "deadline", "not said in the cited lines", title=c.title, stated=stated
                    )
                else:
                    db.add(
                        ActionPointDeadline(
                            action_point_id=point.id, due_date=resolve_deadline(stated, day),
                            stated_as=stated, quote=line.line.text, source=DeadlineSource.STATED,
                            evidence_segment_ids=[line.line.segment_id],
                            acceptance=Acceptance.BINDING, active=True,
                        )
                    )  # fmt: skip
        for c in kept:
            for index, b_refs in c.blocked_by:
                if index in stored and index != c.index:
                    db.add(
                        ActionPointDependency(
                            action_point_id=stored[c.index].id, blocked_by_id=stored[index].id,
                            evidence_segment_ids=[by_ref[r].line.segment_id for r in b_refs],
                        )
                    )  # fmt: skip
                else:
                    log.drop("dependency", "points to no other kept action point", title=c.title)
        db.flush()
        if after_store is not None:
            after_store(db, conversation, list(stored.values()), log)
        db.add(
            ActionExtraction(
                conversation_id=conversation_id, transcript_id=meeting.transcript_id,
                prompt_version=PROMPT_VERSION,
                model=(gateway.model_for("actions.extract", conversation_id)
                       if hasattr(gateway, "model_for") else gateway.model_name),
                calls=log.calls, dropped=log.dropped, created_count=len(stored),
            )
        )  # fmt: skip
        record(
            db,
            actor_id=None,  # the pipeline, not a user
            action=AuditAction.CREATE,
            resource_type="action_extraction",
            resource_id=meeting.transcript_id,
            details={
                "conversation_id": str(conversation_id),
                "prompt_version": PROMPT_VERSION,
                "proposed": len(proposals),
                "created": len(stored),
                "dropped": len(log.dropped),
            },
        )
        if queue is not None:
            # Next: follow-up of open action points from earlier meetings (10.6).
            queue.enqueue("follow_up", {"conversation_id": str(conversation_id)}, session=db)
    logger.info("conversation %s: %d action point(s), %d dropped", conversation_id,
                len(stored), len(log.dropped))  # fmt: skip
    return len(stored)


def dry_run(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    gateway: LLMGateway,
    settings: Settings,
) -> tuple[list[Candidate], dict[str, Line], Log]:
    """Propose and verify, without storing anything (golden evaluation, drafts).
    Returns the kept candidates, the lines by ref, and the log of drops."""
    with sessions() as db:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None:
            raise ActionsInputError(f"conversation {conversation_id} not found")
        owner = db.get(User, conversation.owner_id)
        meeting = load_transcript(db, owner, conversation_id) if owner else None
        if meeting is None:
            raise ActionsInputError(f"conversation {conversation_id} has no transcript")
        day = meeting_day(conversation, settings.local_timezone)
        language = organization_language(db, conversation_id) or settings.summary_language
    lines = [Line(f"S{i}", x) for i, x in enumerate(meeting.lines, start=1)]
    by_ref = {x.ref: x for x in lines}
    log = Log()
    proposals = propose(lines, gateway, conversation_id, day, language,
                        settings.summary_chunk_chars, log)  # fmt: skip
    return verify(proposals, by_ref, gateway, conversation_id, log), by_ref, log
