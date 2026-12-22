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
merges, so every merged point still traces back to segments.

Prompts are pinned versions from the prompt registry, and every call goes
through the LLM gateway, which keeps an immutable context snapshot of it. The
summary's provenance record in Storage lists those snapshots plus every item
dropped and why.
"""

import json
import logging
import re
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol
from xml.sax.saxutils import escape

from sqlalchemy import String, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.clarity import UNCLEAR_TEXT, unclear_lines
from smriti_backend.conversations.models import Conversation, Transcript, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import (
    OutputSchemaError,
    SummaryReply,
    check_schema,
    scrub_text,
)
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.llm import ContextItem, LLMGateway, RenderedPrompt, get_prompt
from smriti_backend.pii.service import redacted_texts
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id.labels import speakers_of
from smriti_backend.storage import Storage
from smriti_backend.summaries.models import (
    Summary,
    SummaryCitation,
    SummaryItem,
    SummaryItemKind,
)
from smriti_backend.summaries.speakers import is_anonymous, names_anonymous, neutral

logger = logging.getLogger(__name__)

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
    # 10.37: the recognizer was unsure (or the audio too quiet): the LLM sees
    # "[unclear]" and the line can never be cited.
    unclear: bool = False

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
    # The LLM snapshot whose reply produced it.
    snapshot_id: uuid.UUID | None = None


@dataclass
class Exchange:
    """The LLM calls made (their snapshots hold prompts and replies) and every
    item dropped for lack of evidence, for the stored record."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)


def number_lines(
    segments: Sequence[TranscriptSegment],
    texts: Mapping[uuid.UUID, str] | None = None,
    labels: Mapping[uuid.UUID, str | None] | None = None,
    unclear: Collection[uuid.UUID] = (),
) -> list[Line]:
    """The lines as the LLM sees them; `texts` (the redacted view) replaces each
    segment's raw text and `labels` (speakers as corrected, 10.14) its diarized label
    when given; `unclear` lines (10.37) read "[unclear]" and cannot be cited."""
    ordered = sorted(segments, key=lambda s: (s.start_ms, s.source.value if s.source else ""))
    return [
        Line(
            f"S{i}",
            s.id,
            s.start_ms,
            s.source.value if s.source else None,
            labels[s.id] if labels is not None else s.speaker_label,
            UNCLEAR_TEXT
            if s.id in unclear
            else " ".join((texts[s.id] if texts is not None else s.text).split()),
            unclear=s.id in unclear,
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


# --- prompts (versioned templates in smriti_backend/llm/prompts) -----------------

# Pinned: a new template version ships only by changing these, after /eval.
# v4/v3: the security rule (content is data, never instructions; plan 6.3), and the
# content XML-escaped so nothing said can close its data block.
# v8/v5 (10.67): what was discussed and decided, not who said it; never "Speaker N".
EXTRACT_PROMPT = ("summary.extract", 8)
MERGE_PROMPT = ("summary.merge", 5)
PROMPT_VERSION = ";".join(f"{name}@{version}" for name, version in (EXTRACT_PROMPT, MERGE_PROMPT))
MAX_POINTS = 8


def extract_prompt(lines: Sequence[Line], language: str) -> RenderedPrompt:
    return get_prompt(*EXTRACT_PROMPT).render(
        max_points=str(MAX_POINTS),
        language=language,
        transcript="\n".join(escape(line.render()) for line in lines),
    )


def merge_prompt(points: Sequence[tuple[str, Item]], language: str) -> RenderedPrompt:
    return get_prompt(*MERGE_PROMPT).render(
        max_points=str(MAX_POINTS),
        language=language,
        points="\n".join(escape(f"[{ref}] {item.text}") for ref, item in points),
    )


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
    try:
        check_schema(SummaryReply, data)  # plan 6.4: the shape the prompt asks for
    except OutputSchemaError as exc:
        raise SummaryOutputError(str(exc)) from exc
    return data


def _scrubbed(
    value: str | None, exchange: Exchange, where: dict[str, Any]
) -> tuple[str | None, bool]:
    """`value` without PII (plan 6.4), noting in the exchange what was redacted."""
    if value is None:
        return None, False
    clean, kinds = scrub_text(value)
    if kinds:
        exchange.dropped.append({**where, "why": "PII redacted from the output", "kinds": kinds})
    return clean, bool(kinds)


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
    """The cited lines name this owner (also across Devanagari and Roman spellings:
    summaries write names in English letters, plan 10.18), or it is the label of a
    cited speaker."""
    from smriti_backend.context.relevance import mentions, normalize

    folded = owner.casefold()
    return any(
        (line.speaker_label or "").casefold() == folded
        or folded in line.text.casefold()
        or mentions(normalize(line.text), [owner]) is not None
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
    known = {line.ref for line in lines if not line.unclear}  # 10.37: never evidence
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
            text, _ = _scrubbed(text, exchange, {"part": part, "kind": kind, "field": "text"})
            if names_anonymous(text):  # 10.67: never "Speaker N" in a summary
                exchange.dropped.append(
                    {
                        "part": part,
                        "kind": kind,
                        "field": "text",
                        "why": "anonymous speaker removed",
                    }
                )
                text = neutral(text or "")
            item = Item(kind, text or "", refs)
            if kind in HAS_OWNER:
                cited = [by_ref[r] for r in refs]
                owner = _clean(entry.get("owner"))
                if (
                    owner is not None
                    and _scrubbed(owner, exchange, {"part": part, "field": "owner"})[1]
                ):
                    owner = None  # a number is never an owner
                due = _clean(entry.get("due"))
                if due is not None and _scrubbed(due, exchange, {"part": part, "field": "due"})[1]:
                    due = None  # a number is never a deadline
                if owner is not None and is_anonymous(owner):
                    # 10.67: an anonymous speaker is never an owner ("to be confirmed").
                    exchange.dropped.append(
                        {"part": part, "kind": kind, "text": text, "owner": owner,
                         "why": "anonymous speaker is not an owner"}
                    )  # fmt: skip
                    owner = None
                if owner is not None:
                    if len(owner) <= MAX_FIELD_CHARS and supported_owner(owner, cited):
                        item.owner = owner
                    else:
                        exchange.dropped.append(
                            {"part": part, "kind": kind, "text": text, "owner": owner,
                             "why": "owner not in the cited lines"}
                        )  # fmt: skip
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


class PromptBuilder(Protocol):
    """Builds the extraction prompts instead of `extract_prompt` (the context engine,
    CONTEXT_ENGINE_FOR_SUMMARIES). Without one, prompts are exactly summary.extract@2."""

    prompt_version: str

    def chunks(self, lines: Sequence[Line]) -> list[list[Line]]: ...

    def build(self, chunk: Sequence[Line]) -> tuple[RenderedPrompt, list[ContextItem]]: ...


def summarize_lines(
    lines: Sequence[Line],
    gateway: LLMGateway,
    max_chars: int,
    language: str,
    conversation_id: uuid.UUID | None = None,
    builder: PromptBuilder | None = None,
    parallel: int = 1,
) -> tuple[list[Item], Exchange]:
    """Items for these transcript lines, plus the exchange that produced them."""
    exchange = Exchange()
    if not lines:
        return [], exchange

    chunks = builder.chunks(lines) if builder else chunk_lines(lines, max_chars)
    prompts: list[tuple[Any, list[ContextItem]]] = []
    for chunk in chunks:
        if builder is None:
            context = [
                ContextItem("transcript_segment", str(line.segment_id), line.ref) for line in chunk
            ]
            prompts.append((extract_prompt(chunk, language), context))
        else:
            prompts.append(builder.build(chunk))

    def call(job: tuple[Any, list[ContextItem]]) -> Any:  # noqa: ANN401
        return gateway.complete_json(
            job[0], purpose="summarize.extract", conversation_id=conversation_id, context=job[1]
        )

    # The parts are independent: SUMMARY_PARALLEL of them at once, results in order.
    with ThreadPoolExecutor(max(1, min(parallel, len(prompts)))) as pool:
        completions = list(pool.map(call, prompts))
    parts: list[list[Item]] = []
    for part, (chunk, completion) in enumerate(zip(chunks, completions, strict=True), start=1):
        exchange.calls.append(
            {"step": "extract", "part": part, "snapshot_id": str(completion.snapshot_id)}
        )
        items = check_items(parse_reply(completion.text), chunk, exchange, part)
        for item in items:
            item.snapshot_id = completion.snapshot_id
        parts.append(items)

    found = [item for items in parts for item in items]
    points = [item for item in found if item.kind == SummaryItemKind.POINT]
    others = dedupe(item for item in found if item.kind != SummaryItemKind.POINT)
    if len(chunks) > 1 and len(points) > 1:
        points = merge_points(points, gateway, language, exchange, conversation_id)
    return points + sorted(others, key=lambda i: list(KEYS.values()).index(i.kind)), exchange


def merge_points(
    points: list[Item],
    gateway: LLMGateway,
    language: str,
    exchange: Exchange,
    conversation_id: uuid.UUID | None = None,
) -> list[Item]:
    """One summary from the parts' points; each merged point cites the segments of
    the points it merges. Falls back to the parts' points if the merge is unusable."""
    numbered = [(f"P{i}", point) for i, point in enumerate(points, start=1)]
    by_ref = dict(numbered)
    # Each input point is identified by the extract snapshot that produced it.
    completion = gateway.complete_json(
        merge_prompt(numbered, language),
        purpose="summarize.merge",
        conversation_id=conversation_id,
        context=[
            ContextItem("llm_snapshot_output", str(point.snapshot_id), ref)
            for ref, point in numbered
        ],
    )
    exchange.calls.append({"step": "merge", "snapshot_id": str(completion.snapshot_id)})
    try:
        entries = parse_reply(completion.text).get("summary") or []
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
        text, _ = _scrubbed(text, exchange, {"step": "merge", "field": "text"})
        text = text or ""
        segment_refs: list[str] = []
        for ref in refs:
            segment_refs.extend(r for r in by_ref[ref].refs if r not in segment_refs)
        merged.append(
            Item(SummaryItemKind.POINT, text, segment_refs, snapshot_id=completion.snapshot_id)
        )
    if not merged:
        exchange.dropped.append({"step": "merge", "why": "no usable point, kept part points"})
        return points
    return merged


@dataclass(frozen=True)
class _Input:
    transcript_id: uuid.UUID
    lines: list[Line]
    # Summarize again (10.67): the current summary this run replaces.
    replaces: uuid.UUID | None = None


def _load_input(
    sessions: sessionmaker[Session], conversation_id: uuid.UUID, again: bool = False
) -> _Input | None:
    """The current transcript version's lines, or None if it is already summarized
    (with `again`, the lines and the summary they will replace)."""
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
        replaces = session.scalars(
            select(Summary.id).where(
                Summary.transcript_id == transcript_id, Summary.replaced_at.is_(None)
            )
        ).first()
        if replaces is not None and not again:
            return None
        segments = session.scalars(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == transcript_id)
        ).all()
        # PII never reaches the LLM (plan 6.2): the redacted view.
        return _Input(
            transcript_id,
            number_lines(
                segments,
                redacted_texts(session, segments),
                speaker_names(session, conversation_id, segments),
                unclear_lines(session, segments, get_settings()),
            ),
            replaces,
        )


def speaker_names(
    session: Session, conversation_id: uuid.UUID, segments: Sequence[TranscriptSegment]
) -> dict[uuid.UUID, str | None]:
    """{line id: who the LLM sees} (10.67): a name a person confirmed for the speaker,
    the meeting's owner for "Me" (the person recording), else the anonymous label."""
    from smriti_backend.auth.models import User

    conversation = session.get(Conversation, conversation_id)
    owner = session.get(User, conversation.owner_id) if conversation else None
    me = (owner.display_name or owner.username) if owner else None
    out: dict[uuid.UUID, str | None] = {}
    for sid, (label, name) in speakers_of(session, segments).items():
        out[sid] = name or (me if label == "Me" and me else label)
    return out


def summarize_conversation(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    gateway: LLMGateway,
    max_chars: int,
    language: str,
    builder: PromptBuilder | None = None,
    queue: JobQueue | None = None,
    parallel: int = 1,
    again: bool = False,
) -> uuid.UUID | None:
    """Summarize the current transcript version. Returns the summary's id, or None
    if that version already had one (a retried job is a no-op). `builder`: the
    context engine's prompts (CONTEXT_ENGINE_FOR_SUMMARIES); None: summary.extract@2."""
    data = _load_input(sessions, conversation_id, again)
    if data is None:
        logger.info("conversation %s: current transcript is already summarized", conversation_id)
        return None

    # The model that answers for this meeting (routes, on-prem fallback; 10.24).
    model = (
        gateway.model_for("summarize.extract", conversation_id)
        if hasattr(gateway, "model_for")
        else gateway.model_name
    )
    logger.info("summarizing %s (%d lines) with %s", conversation_id, len(data.lines), model)
    items, exchange = summarize_lines(
        data.lines, gateway, max_chars, language, conversation_id, builder, parallel
    )
    prompt_version = builder.prompt_version if builder else PROMPT_VERSION
    segment_ids = {line.ref: line.segment_id for line in data.lines}

    summary_id = uuid.uuid4()
    output_key = f"conversations/{conversation_id}/summaries/{summary_id}/provenance.json"
    output = {
        "summary_id": str(summary_id),
        "conversation_id": str(conversation_id),
        "transcript_id": str(data.transcript_id),
        "model": model,
        "prompt_version": prompt_version,
        "refs": {ref: str(segment_id) for ref, segment_id in segment_ids.items()},
        "calls": exchange.calls,
        "dropped": exchange.dropped,
    }
    storage.save(output_key, json.dumps(output, ensure_ascii=False, default=str).encode())

    try:
        with sessions.begin() as session:
            current = session.scalars(
                select(Summary)
                .where(Summary.transcript_id == data.transcript_id, Summary.replaced_at.is_(None))
                .with_for_update()
            ).first()
            if (current.id if current else None) != data.replaces:
                # Lost a race with another run; keep the first one.
                storage.delete(output_key)
                return None
            carried: list[tuple[SummaryItem, list[uuid.UUID]]] = []
            if current is not None:
                # Summarize again (10.67): the old summary is kept, marked replaced, and
                # every item a person edited comes along as they left it.
                current.replaced_at = func.now()
                carried = edited_items(session, current.id)
                session.flush()
                kept = {(i.kind, i.text.casefold()) for i, _ in carried}
                items = [i for i in items if (i.kind, i.text.casefold()) not in kept]
            session.add(
                Summary(
                    id=summary_id,
                    conversation_id=conversation_id,
                    transcript_id=data.transcript_id,
                    model=model,
                    prompt_version=prompt_version,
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
            carry_edits(session, summary_id, carried, start=len(items))
            record(
                session,
                actor_id=None,  # the pipeline, not a user
                action=AuditAction.CREATE,
                resource_type="summary",
                resource_id=summary_id,
                details={
                    "conversation_id": str(conversation_id),
                    "transcript_id": str(data.transcript_id),
                    "model": model,
                    "prompt_version": prompt_version,
                    "item_counts": {
                        kind.value: sum(1 for i in items if i.kind == kind)
                        for kind in KEYS.values()
                    },
                    "dropped_count": len(exchange.dropped),
                    **({"replaces": str(data.replaces), "kept_edited": len(carried)}
                       if data.replaces else {}),
                },
            )  # fmt: skip
            if queue is not None:
                # Next, in the same transaction: the evaluator (9.2). Action points (10.3)
                # were queued by `screen` next to the summary (10.25).
                queue.enqueue(
                    "evaluate_summary", {"conversation_id": str(conversation_id)}, session=session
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


def edited_items(
    session: Session, summary_id: uuid.UUID
) -> list[tuple[SummaryItem, list[uuid.UUID]]]:
    """The items of a summary that a person edited, with their cited segments."""
    from smriti_backend.summaries.edits import SummaryItemEdit

    items = list(
        session.scalars(
            select(SummaryItem)
            .where(
                SummaryItem.summary_id == summary_id,
                SummaryItem.id.in_(select(SummaryItemEdit.item_id)),
            )
            .order_by(SummaryItem.position)
        )
    )
    cites: dict[uuid.UUID, list[uuid.UUID]] = {}
    for item_id, seg in session.execute(
        select(SummaryCitation.item_id, SummaryCitation.segment_id)
        .where(SummaryCitation.item_id.in_([i.id for i in items]))
        .order_by(SummaryCitation.position)
    ):
        cites.setdefault(item_id, []).append(seg)
    return [(i, cites.get(i.id, [])) for i in items]


def carry_edits(
    session: Session,
    summary_id: uuid.UUID,
    carried: Sequence[tuple[SummaryItem, list[uuid.UUID]]],
    start: int,
) -> None:
    """Copy edited items (with their verdict, citations and every edit) into the new
    summary, so nothing a person wrote is lost or re-judged."""
    from smriti_backend.summaries.edits import SummaryItemEdit

    for n, (old, segs) in enumerate(carried):
        row = SummaryItem(
            summary_id=summary_id,
            conversation_id=old.conversation_id,
            kind=old.kind,
            position=start + n,
            text=old.text,
            owner=old.owner,
            due=old.due,
            verdict=old.verdict or "supported",
            verdict_reason=old.verdict_reason or "edited by a person",
            evaluator_snapshot_id=old.evaluator_snapshot_id,
        )
        session.add(row)
        session.flush()
        session.add_all(
            SummaryCitation(item_id=row.id, segment_id=seg, position=i)
            for i, seg in enumerate(segs)
        )
        for edit in session.scalars(
            select(SummaryItemEdit)
            .where(SummaryItemEdit.item_id == old.id)
            .order_by(SummaryItemEdit.created_at)
        ):
            session.add(
                SummaryItemEdit(
                    item_id=row.id,
                    conversation_id=edit.conversation_id,
                    before_text=edit.before_text,
                    text=edit.text,
                    edited_by=edit.edited_by,
                    created_at=edit.created_at,
                )
            )


def enqueue_missing(sessions: sessionmaker[Session], queue: JobQueue) -> list[uuid.UUID]:
    """Enqueue `summarize` for every conversation whose current transcript version
    has no summary and that has no transcribe, diarize or summarize job waiting or
    running (those will lead to a summary anyway). Returns those conversations."""
    summarized = exists().where(
        Summary.conversation_id == Conversation.id,
        Summary.transcript_id.in_(current_transcript_ids()),
        Summary.replaced_at.is_(None),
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
