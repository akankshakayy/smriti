"""The `summarize` stage: summary, decisions, commitments and action items.

Summarizes the conversation's current transcript version with the on-prem LLM
and stores the result as a `summaries` row whose items each cite the segments
they rest on (CLAUDE.md rule 3). The LLM never sees segment UUIDs: lines are
numbered S1, S2, ... and its citations are mapped back. Everything it returns
is checked against the transcript before it is kept:

- an item without a citation to a real line of the transcript is dropped;
- an owner or due date is kept only if the cited lines contain it (or, for an
  owner, it is the cited speaker's anonymous label); otherwise it is unknown.

Long meetings are summarized in parts of SUMMARY_CHUNK_CHARS; the parts'
summary points are then merged by a second call that cites the points it
merges, so every merged point still traces back to segments. The whole LLM
exchange, including what was dropped and why, is kept in Storage.
"""

import json
import logging
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import String, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation, Transcript, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.llm import ChatModel, Message
from smriti_backend.storage import Storage
from smriti_backend.summaries.models import (
    Summary,
    SummaryCitation,
    SummaryItem,
    SummaryItemKind,
)

logger = logging.getLogger(__name__)

PROMPT_VERSION = "summary-v1"
# Longest owner / due kept (the columns are 200 characters).
MAX_FIELD_CHARS = 200
# Words an LLM uses for "not known"; treated as no value.
UNKNOWN_WORDS = {"", "unknown", "none", "null", "n/a", "na", "not specified", "unspecified", "tbd"}

# JSON key in the LLM reply -> item kind, in display order.
KEYS: dict[str, SummaryItemKind] = {
    "summary": SummaryItemKind.POINT,
    "decisions": SummaryItemKind.DECISION,
    "commitments": SummaryItemKind.COMMITMENT,
    "action_items": SummaryItemKind.ACTION_ITEM,
}
HAS_OWNER = {SummaryItemKind.COMMITMENT, SummaryItemKind.ACTION_ITEM}


class SummaryInputError(Exception):
    """The conversation cannot be summarized as it stands; retrying will not help."""


class SummaryOutputError(Exception):
    """The LLM's reply is not the JSON asked for; a retry may do better."""


@dataclass(frozen=True)
class Line:
    """One transcript segment as the LLM sees it."""

    ref: str  # "S12"
    segment_id: uuid.UUID
    start_ms: int
    source: str | None
    speaker_label: str | None
    text: str

    def render(self) -> str:
        seconds = self.start_ms // 1000
        stamp = f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
        who = self.speaker_label or "unknown speaker"
        track = f", {self.source}" if self.source else ""
        return f"[{self.ref}] {stamp} {who}{track}: {self.text}"


@dataclass
class Item:
    kind: SummaryItemKind
    text: str
    refs: list[str]
    owner: str | None = None
    due: str | None = None


@dataclass
class Exchange:
    """Everything sent to and received from the LLM, for the stored record."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)


def number_lines(segments: Sequence[TranscriptSegment]) -> list[Line]:
    ordered = sorted(segments, key=lambda s: (s.start_ms, s.source.value if s.source else ""))
    return [
        Line(
            f"S{i}",
            s.id,
            s.start_ms,
            s.source.value if s.source else None,
            s.speaker_label,
            " ".join(s.text.split()),
        )
        for i, s in enumerate(ordered, start=1)
    ]


def chunk_lines(lines: Sequence[Line], max_chars: int) -> list[list[Line]]:
    """Consecutive lines in parts of at most max_chars rendered characters (a single
    longer line gets a part of its own)."""
    chunks: list[list[Line]] = []
    size = 0
    for line in lines:
        length = len(line.render()) + 1
        if chunks and size + length <= max_chars:
            chunks[-1].append(line)
            size += length
        else:
            chunks.append([line])
            size = length
    return chunks


# --- prompts -----------------------------------------------------------------

EXTRACT_SYSTEM = """\
You summarize a part of a recorded meeting from its transcript. The speech may be \
English, Hindi or a mix of both (Hinglish); the transcript may contain recognition \
errors. Speaker labels such as "Speaker 2" are anonymous: never guess who they are.

Each transcript line starts with its reference in brackets, e.g. [S12].

Reply with one JSON object and nothing else:
{{
  "summary":      [{{"text": "...", "citations": ["S1"]}}],
  "decisions":    [{{"text": "...", "citations": ["S4"]}}],
  "commitments":  [{{"text": "...", "owner": "...", "due": "...", "citations": ["S7"]}}],
  "action_items": [{{"text": "...", "owner": "...", "due": "...", "citations": ["S9"]}}]
}}

Rules:
- Use only what the transcript says. Do not add facts, opinions or advice.
- Every item cites the references of the lines that support it. No support, no item.
- "summary": the main points discussed, at most {max_points}, most important first.
- "decisions": things the participants agreed or decided. Proposals are not decisions.
- "commitments": promises a participant made ("I will send the deck").
- "action_items": tasks that need to be done, whether or not someone took them.
- "owner": the responsible person exactly as named in the cited lines, or the \
speaker label (e.g. "Speaker 2") of the cited line where that speaker commits \
themselves. If it is not clear, use null. Never invent a name.
- "due": the deadline in the exact words of the cited lines (e.g. "Friday"). If no \
deadline was said, use null. Never invent a date.
- Use empty lists when there is nothing of a kind.
- Write "text" in {language}; keep names, numbers and quoted words as spoken."""

MERGE_SYSTEM = """\
You merge summary points from consecutive parts of one meeting into a single \
summary of the whole meeting. Each point starts with its reference in brackets, \
e.g. [P3].

Reply with one JSON object and nothing else:
{{"summary": [{{"text": "...", "citations": ["P1", "P4"]}}]}}

Rules:
- At most {max_points} points, most important first; combine points that overlap.
- Every point cites the references of the input points it is based on.
- Use only what the input points say. Do not add facts.
- Write "text" in {language}."""

MAX_POINTS = 8


def extract_messages(lines: Sequence[Line], language: str) -> list[Message]:
    return [
        {
            "role": "system",
            "content": EXTRACT_SYSTEM.format(max_points=MAX_POINTS, language=language),
        },
        {"role": "user", "content": "Transcript:\n" + "\n".join(line.render() for line in lines)},
    ]


def merge_messages(points: Sequence[tuple[str, Item]], language: str) -> list[Message]:
    rendered = "\n".join(f"[{ref}] {item.text}" for ref, item in points)
    return [
        {
            "role": "system",
            "content": MERGE_SYSTEM.format(max_points=MAX_POINTS, language=language),
        },
        {"role": "user", "content": "Points:\n" + rendered},
    ]


# --- checking the LLM's reply ---------------------------------------------------

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def parse_reply(reply: str) -> dict[str, Any]:
    match = _FENCE.match(reply)
    text = match.group(1) if match else reply
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SummaryOutputError(f"LLM reply is not JSON: {reply[:300]!r}") from exc
    if not isinstance(data, dict):
        raise SummaryOutputError(f"LLM reply is not a JSON object: {reply[:300]!r}")
    return data


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return None if text.casefold().strip(" .") in UNKNOWN_WORDS else text


def _refs(value: object, known: set[str]) -> list[str]:
    prefix = next(iter(known), "")[:1]
    if isinstance(value, int) and not isinstance(value, bool):
        value = [str(value)]
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    refs: list[str] = []
    for ref in value:
        if isinstance(ref, int) and not isinstance(ref, bool):
            ref = str(ref)
        if isinstance(ref, str):
            ref = ref.strip().strip("[]").upper()
            if ref.isdigit() and prefix:  # small models sometimes drop the letter
                ref = prefix + ref
            if ref in known and ref not in refs:
                refs.append(ref)
    return refs


def supported_owner(owner: str, cited: Sequence[Line]) -> bool:
    """The cited lines name this owner, or it is the label of a cited speaker."""
    folded = owner.casefold()
    return any(
        (line.speaker_label or "").casefold() == folded or folded in line.text.casefold()
        for line in cited
    )


def supported_due(due: str, cited: Sequence[Line]) -> bool:
    folded = due.casefold()
    return any(folded in line.text.casefold() for line in cited)


def check_items(
    data: dict[str, Any], lines: Sequence[Line], exchange: Exchange, part: int
) -> list[Item]:
    """The items of one extraction reply that are backed by the transcript."""
    by_ref = {line.ref: line for line in lines}
    known = set(by_ref)
    items: list[Item] = []
    for key, kind in KEYS.items():
        entries = data.get(key) or []
        if not isinstance(entries, list):
            raise SummaryOutputError(f"{key!r} is not a list")
        for entry in entries:
            if not isinstance(entry, dict):
                exchange.dropped.append(
                    {"part": part, "kind": kind, "entry": entry, "why": "not an object"}
                )
                continue
            text = _clean(entry.get("text"))
            refs = _refs(entry.get("citations"), known)
            if text is None:
                exchange.dropped.append(
                    {"part": part, "kind": kind, "entry": entry, "why": "no text"}
                )
                continue
            if not refs:
                exchange.dropped.append(
                    {"part": part, "kind": kind, "entry": entry, "why": "no valid citation"}
                )
                continue
            item = Item(kind, text, refs)
            if kind in HAS_OWNER:
                cited = [by_ref[r] for r in refs]
                owner = _clean(entry.get("owner"))
                if owner is not None:
                    if len(owner) <= MAX_FIELD_CHARS and supported_owner(owner, cited):
                        item.owner = owner
                    else:
                        exchange.dropped.append(
                            {"part": part, "kind": kind, "text": text, "owner": owner,
                             "why": "owner not in the cited lines"}
                        )  # fmt: skip
                due = _clean(entry.get("due"))
                if due is not None:
                    if len(due) <= MAX_FIELD_CHARS and supported_due(due, cited):
                        item.due = due
                    else:
                        exchange.dropped.append(
                            {"part": part, "kind": kind, "text": text, "due": due,
                             "why": "due date not in the cited lines"}
                        )  # fmt: skip
            items.append(item)
    return items


def dedupe(items: Iterable[Item]) -> list[Item]:
    """Items repeated across parts (same kind and text) become one, citing both."""
    seen: dict[tuple[SummaryItemKind, str], Item] = {}
    result: list[Item] = []
    for item in items:
        key = (item.kind, item.text.casefold())
        if key in seen:
            first = seen[key]
            first.refs.extend(r for r in item.refs if r not in first.refs)
            first.owner = first.owner or item.owner
            first.due = first.due or item.due
        else:
            seen[key] = item
            result.append(item)
    return result


# --- the stage ------------------------------------------------------------------


def summarize_lines(
    lines: Sequence[Line], llm: ChatModel, max_chars: int, language: str
) -> tuple[list[Item], Exchange]:
    """Items for these transcript lines, plus the exchange that produced them."""
    exchange = Exchange()
    if not lines:
        return [], exchange

    chunks = chunk_lines(lines, max_chars)
    parts: list[list[Item]] = []
    for part, chunk in enumerate(chunks, start=1):
        messages = extract_messages(chunk, language)
        reply = llm.complete_json(messages)
        exchange.calls.append(
            {"step": "extract", "part": part, "messages": messages, "reply": reply}
        )
        parts.append(check_items(parse_reply(reply), chunk, exchange, part))

    found = [item for items in parts for item in items]
    points = [item for item in found if item.kind == SummaryItemKind.POINT]
    others = dedupe(item for item in found if item.kind != SummaryItemKind.POINT)
    if len(chunks) > 1 and len(points) > 1:
        points = merge_points(points, llm, language, exchange)
    return points + sorted(others, key=lambda i: list(KEYS.values()).index(i.kind)), exchange


def merge_points(
    points: list[Item], llm: ChatModel, language: str, exchange: Exchange
) -> list[Item]:
    """One summary from the parts' points; each merged point cites the segments of
    the points it merges. Falls back to the parts' points if the merge is unusable."""
    numbered = [(f"P{i}", point) for i, point in enumerate(points, start=1)]
    by_ref = dict(numbered)
    messages = merge_messages(numbered, language)
    reply = llm.complete_json(messages)
    exchange.calls.append({"step": "merge", "messages": messages, "reply": reply})
    try:
        entries = parse_reply(reply).get("summary") or []
        if not isinstance(entries, list):
            raise SummaryOutputError("'summary' is not a list")
    except SummaryOutputError as exc:
        exchange.dropped.append(
            {"step": "merge", "why": f"unusable merge, kept part points: {exc}"}
        )
        return points

    merged: list[Item] = []
    for entry in entries:
        text = _clean(entry.get("text")) if isinstance(entry, dict) else None
        refs = _refs(entry.get("citations"), set(by_ref)) if isinstance(entry, dict) else []
        if text is None or not refs:
            exchange.dropped.append({"step": "merge", "entry": entry, "why": "no text or citation"})
            continue
        segment_refs: list[str] = []
        for ref in refs:
            segment_refs.extend(r for r in by_ref[ref].refs if r not in segment_refs)
        merged.append(Item(SummaryItemKind.POINT, text, segment_refs))
    if not merged:
        exchange.dropped.append({"step": "merge", "why": "no usable point, kept part points"})
        return points
    return merged


@dataclass(frozen=True)
class _Input:
    transcript_id: uuid.UUID
    lines: list[Line]


def _summary_exists(session: Session, transcript_id: uuid.UUID) -> bool:
    stmt = select(Summary.id).where(Summary.transcript_id == transcript_id)
    return session.scalars(stmt).first() is not None


def _load_input(sessions: sessionmaker[Session], conversation_id: uuid.UUID) -> _Input | None:
    """The current transcript version's lines, or None if it is already summarized."""
    with sessions() as session:
        if session.get(Conversation, conversation_id) is None:
            raise SummaryInputError(f"conversation {conversation_id} not found")
        transcript_id = session.scalars(
            select(Transcript.id).where(
                Transcript.conversation_id == conversation_id,
                Transcript.id.in_(current_transcript_ids()),
            )
        ).first()
        if transcript_id is None:
            raise SummaryInputError(f"conversation {conversation_id} has no transcript")
        if _summary_exists(session, transcript_id):
            return None
        segments = session.scalars(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == transcript_id)
        ).all()
        return _Input(transcript_id, number_lines(segments))


def summarize_conversation(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    llm: ChatModel,
    max_chars: int,
    language: str,
) -> uuid.UUID | None:
    """Summarize the current transcript version. Returns the summary's id, or None
    if that version already had one (a retried job is a no-op)."""
    data = _load_input(sessions, conversation_id)
    if data is None:
        logger.info("conversation %s: current transcript is already summarized", conversation_id)
        return None

    logger.info(
        "summarizing %s (%d lines) with %s", conversation_id, len(data.lines), llm.model_name
    )
    items, exchange = summarize_lines(data.lines, llm, max_chars, language)
    segment_ids = {line.ref: line.segment_id for line in data.lines}

    summary_id = uuid.uuid4()
    output_key = f"conversations/{conversation_id}/summaries/{summary_id}/llm.json"
    output = {
        "summary_id": str(summary_id),
        "conversation_id": str(conversation_id),
        "transcript_id": str(data.transcript_id),
        "model": llm.model_name,
        "prompt_version": PROMPT_VERSION,
        "refs": {ref: str(segment_id) for ref, segment_id in segment_ids.items()},
        "calls": exchange.calls,
        "dropped": exchange.dropped,
    }
    storage.save(output_key, json.dumps(output, ensure_ascii=False, default=str).encode())

    try:
        with sessions.begin() as session:
            if _summary_exists(session, data.transcript_id):
                # Lost a race with another run; keep the first one.
                storage.delete(output_key)
                return None
            session.add(
                Summary(
                    id=summary_id,
                    conversation_id=conversation_id,
                    transcript_id=data.transcript_id,
                    model=llm.model_name,
                    prompt_version=PROMPT_VERSION,
                    raw_output_key=output_key,
                )
            )
            session.flush()
            for position, item in enumerate(items):
                row = SummaryItem(
                    summary_id=summary_id,
                    conversation_id=conversation_id,
                    kind=item.kind,
                    position=position,
                    text=item.text,
                    owner=item.owner,
                    due=item.due,
                )
                session.add(row)
                session.flush()
                session.add_all(
                    SummaryCitation(item_id=row.id, segment_id=segment_ids[ref], position=i)
                    for i, ref in enumerate(item.refs)
                )
            record(
                session,
                actor_id=None,  # the pipeline, not a user
                action=AuditAction.CREATE,
                resource_type="summary",
                resource_id=summary_id,
                details={
                    "conversation_id": str(conversation_id),
                    "transcript_id": str(data.transcript_id),
                    "model": llm.model_name,
                    "prompt_version": PROMPT_VERSION,
                    "item_counts": {
                        kind.value: sum(1 for i in items if i.kind == kind)
                        for kind in KEYS.values()
                    },
                    "dropped_count": len(exchange.dropped),
                },
            )
    except BaseException:
        if storage.exists(output_key):
            storage.delete(output_key)
        raise
    logger.info(
        "conversation %s: summary %s, %d items, %d dropped",
        conversation_id,
        summary_id,
        len(items),
        len(exchange.dropped),
    )
    return summary_id


def enqueue_missing(sessions: sessionmaker[Session], queue: JobQueue) -> list[uuid.UUID]:
    """Enqueue `summarize` for every conversation whose current transcript version
    has no summary and that has no transcribe, diarize or summarize job waiting or
    running (those will lead to a summary anyway). Returns those conversations."""
    summarized = exists().where(
        Summary.conversation_id == Conversation.id,
        Summary.transcript_id.in_(current_transcript_ids()),
    )
    transcribed = exists().where(Transcript.conversation_id == Conversation.id)
    busy = exists().where(
        Job.stage.in_(["transcribe", "diarize", "summarize"]),
        Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        Job.payload["conversation_id"].astext == func.cast(Conversation.id, String),
    )
    with sessions.begin() as session:
        ids = list(
            session.scalars(
                select(Conversation.id)
                .where(transcribed, ~summarized, ~busy)
                .order_by(Conversation.created_at)
            )
        )
        for conversation_id in ids:
            queue.enqueue("summarize", {"conversation_id": str(conversation_id)}, session=session)
    return ids
