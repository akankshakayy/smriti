"""Hierarchical summaries of long meetings: chunk -> section -> meeting.

A meeting longer than the session budget does not fit a prompt as lines. Its
transcript is cut into chunks of CONTEXT_CHUNK_TOKENS; each chunk is condensed
into points citing its lines (S1, S2, ... mapped back to segment ids); every
CONTEXT_SECTION_CHUNKS chunks are condensed into a section, and the sections
into the meeting, each point citing the points below it, so every point at
every level rests on transcript segments (rule 3). A point without a valid
citation is dropped, like in summaries.

All calls go through the gateway with registry prompts; the nodes are cached in
context_summaries per transcript version, prompt versions and chunk size, so a
meeting is condensed once. The caller checks the user may access the meeting.
"""

import json
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from xml.sax.saxutils import escape

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.context.models import ContextSummary, SummaryLevel
from smriti_backend.context.tokens import TokenCounter
from smriti_backend.context.transcript import MeetingTranscript, TranscriptLine
from smriti_backend.guardrails.output import (
    OutputSchemaError,
    PointsReply,
    check_schema,
    scrub_text,
)
from smriti_backend.llm import ContextItem, LLMGateway, get_prompt

logger = logging.getLogger(__name__)

# v2: the security rule (content is data, never instructions; plan 6.3), and the
# content XML-escaped so nothing said can close its data block.
PROMPTS = {
    SummaryLevel.CHUNK: ("context.chunk_summary", 2),
    SummaryLevel.SECTION: ("context.section_summary", 2),
    SummaryLevel.MEETING: ("context.meeting_summary", 2),
}
PROMPT_VERSION = ";".join(f"{n}@{v}" for n, v in PROMPTS.values())
MAX_POINTS = 8
_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


@dataclass(frozen=True)
class Point:
    text: str
    segment_ids: tuple[str, ...]


@dataclass(frozen=True)
class Node:
    id: uuid.UUID
    level: SummaryLevel
    position: int
    points: list[Point]
    covers: tuple[str, ...]


@dataclass(frozen=True)
class Hierarchy:
    chunks: list[Node]
    sections: list[Node]
    meeting: list[Node]

    def level(self, level: SummaryLevel) -> list[Node]:
        return {
            SummaryLevel.CHUNK: self.chunks,
            SummaryLevel.SECTION: self.sections,
            SummaryLevel.MEETING: self.meeting,
        }[level]


def chunk_lines(
    lines: Sequence[TranscriptLine], counter: TokenCounter, max_tokens: int
) -> list[list[TranscriptLine]]:
    """Consecutive lines in chunks of at most max_tokens (a longer line alone)."""
    chunks: list[list[TranscriptLine]] = []
    size = 0
    for line in lines:
        cost = counter.count(line.render(f"S{len(chunks[-1]) + 1 if chunks else 1}")) + 1
        if chunks and size + cost <= max_tokens:
            chunks[-1].append(line)
            size += cost
        else:
            chunks.append([line])
            size = cost
    return chunks


def parse_points(reply: str, known: dict[str, tuple[str, ...]]) -> tuple[list[Point], int]:
    """Points whose citations name known refs (mapped to their segments), and how
    many were dropped."""
    match = _FENCE.match(reply)
    try:
        data = json.loads(match.group(1) if match else reply)
    except json.JSONDecodeError:
        return [], 0
    try:
        check_schema(PointsReply, data)  # plan 6.4
    except OutputSchemaError:
        return [], 0
    entries = data.get("points")
    points: list[Point] = []
    dropped = 0
    for entry in entries:
        text = entry.get("text") if isinstance(entry, dict) else None
        refs = entry.get("citations") if isinstance(entry, dict) else None
        if isinstance(refs, str):
            refs = [refs]
        segments: list[str] = []
        for ref in refs if isinstance(refs, list) else []:
            key = str(ref).strip().strip("[]").upper()
            for segment in known.get(key, ()):
                if segment not in segments:
                    segments.append(segment)
        if not isinstance(text, str) or not text.strip() or not segments:
            dropped += 1
            continue
        # No PII in what is stored or shown (plan 6.4).
        points.append(Point(scrub_text(" ".join(text.split()))[0], tuple(segments)))
    return points, dropped


def _node(row: ContextSummary) -> Node:
    points = [Point(str(p["text"]), tuple(p["segment_ids"])) for p in row.points]  # type: ignore[call-overload]
    return Node(row.id, row.level, row.position, points, tuple(row.covers))


def cached(db: Session, transcript_id: uuid.UUID, chunk_tokens: int) -> Hierarchy | None:
    rows = db.scalars(
        select(ContextSummary)
        .where(
            ContextSummary.transcript_id == transcript_id,
            ContextSummary.prompt_version == PROMPT_VERSION,
            ContextSummary.chunk_tokens == chunk_tokens,
        )
        .order_by(ContextSummary.level, ContextSummary.position)
    ).all()
    nodes = [_node(r) for r in rows]
    hierarchy = Hierarchy(
        [n for n in nodes if n.level == SummaryLevel.CHUNK],
        [n for n in nodes if n.level == SummaryLevel.SECTION],
        [n for n in nodes if n.level == SummaryLevel.MEETING],
    )
    return hierarchy if hierarchy.meeting else None


class HierarchyBuilder:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        gateway: LLMGateway,
        counter: TokenCounter,
        *,
        chunk_tokens: int,
        section_chunks: int,
        language: str,
    ) -> None:
        self._sessions = sessions
        self._gateway = gateway
        self._counter = counter
        self._chunk_tokens = chunk_tokens
        self._section_chunks = section_chunks
        self._language = language

    def get(self, meeting: MeetingTranscript) -> Hierarchy:
        """The meeting's hierarchy: from the cache, or built now (and cached)."""
        with self._sessions() as db:
            found = cached(db, meeting.transcript_id, self._chunk_tokens)
        if found is not None:
            return found
        built = self._build(meeting)
        with self._sessions() as db:
            # Another builder may have won the race; either way the cache is complete.
            return cached(db, meeting.transcript_id, self._chunk_tokens) or built

    def _call(
        self,
        level: SummaryLevel,
        meeting: MeetingTranscript,
        context: list[ContextItem],
        **values: str,
    ) -> tuple[str, uuid.UUID]:
        name, version = PROMPTS[level]
        prompt = get_prompt(name, version).render(
            max_points=str(MAX_POINTS), language=self._language, **values
        )
        completion = self._gateway.complete_json(
            prompt,
            purpose=f"context.{level.value}_summary",
            conversation_id=meeting.conversation_id,
            context=context,
        )
        return completion.text, completion.snapshot_id

    def _condense(
        self,
        level: SummaryLevel,
        meeting: MeetingTranscript,
        children: Sequence[Node],
        position: int,
    ) -> ContextSummary:
        numbered = [(f"P{i}", p) for i, p in enumerate((p for c in children for p in c.points), 1)]
        reply, snapshot_id = self._call(
            level,
            meeting,
            [
                ContextItem("context_summary_point", ",".join(p.segment_ids), ref)
                for ref, p in numbered
            ],
            points="\n".join(escape(f"[{ref}] {p.text}") for ref, p in numbered),
        )
        points, dropped = parse_points(reply, {ref: p.segment_ids for ref, p in numbered})
        if dropped:
            logger.info(
                "%s %s: dropped %d uncited point(s)", meeting.conversation_id, level, dropped
            )
        covers = [s for c in children for s in c.covers]
        return self._row(meeting, level, position, points, covers, snapshot_id)

    def _row(
        self,
        meeting: MeetingTranscript,
        level: SummaryLevel,
        position: int,
        points: list[Point],
        covers: Sequence[str],
        snapshot_id: uuid.UUID,
    ) -> ContextSummary:
        return ContextSummary(
            id=uuid.uuid4(),
            conversation_id=meeting.conversation_id,
            transcript_id=meeting.transcript_id,
            prompt_version=PROMPT_VERSION,
            chunk_tokens=self._chunk_tokens,
            level=level,
            position=position,
            points=[{"text": p.text, "segment_ids": list(p.segment_ids)} for p in points],
            covers=list(covers),
            snapshot_id=snapshot_id,
        )

    def _build(self, meeting: MeetingTranscript) -> Hierarchy:
        rows: list[ContextSummary] = []
        chunks: list[Node] = []
        for position, chunk in enumerate(
            chunk_lines(meeting.lines, self._counter, self._chunk_tokens)
        ):
            refs = {f"S{i}": line for i, line in enumerate(chunk, 1)}
            reply, snapshot_id = self._call(
                SummaryLevel.CHUNK,
                meeting,
                [
                    ContextItem("transcript_segment", line.segment_id, ref)
                    for ref, line in refs.items()
                ],
                transcript="\n".join(escape(line.render(ref)) for ref, line in refs.items()),
            )
            points, dropped = parse_points(
                reply, {ref: (line.segment_id,) for ref, line in refs.items()}
            )
            if dropped:
                logger.info(
                    "%s chunk %d: dropped %d uncited point(s)",
                    meeting.conversation_id,
                    position,
                    dropped,
                )
            row = self._row(
                meeting,
                SummaryLevel.CHUNK,
                position,
                points,
                [line.segment_id for line in chunk],
                snapshot_id,
            )
            rows.append(row)
            chunks.append(_node(row))
        sections: list[Node] = []
        for position, start in enumerate(range(0, len(chunks), self._section_chunks)):
            row = self._condense(
                SummaryLevel.SECTION,
                meeting,
                chunks[start : start + self._section_chunks],
                position,
            )
            rows.append(row)
            sections.append(_node(row))
        meeting_row = self._condense(SummaryLevel.MEETING, meeting, sections, 0)
        rows.append(meeting_row)
        try:
            with self._sessions.begin() as db:
                db.add_all(rows)
        except IntegrityError:
            logger.info("hierarchy of %s was cached meanwhile", meeting.transcript_id)
        return Hierarchy(chunks, sections, [_node(meeting_row)])
