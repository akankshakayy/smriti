"""The context assembler: one function builds every prompt's context from three
layers (CLAUDE.md, "Context engineering").

- global: glossary terms and people, only those the session mentions (matched
  across Devanagari and Roman spellings, `context.relevance`), never the table;
- workspace: notes, pinned meetings (and, later, documents) of the user's
  workspaces;
- session: the question, the meeting (its lines, or a level of its
  hierarchical summary when it is longer than the budget), and items the caller
  retrieved (passed as references; their text is loaded here).

Each layer has a token budget (CONTEXT_*_TOKENS) that is never exceeded: items
are ranked, deduplicated and added while the layer's rendered text, counted
with the model's tokenizer, still fits. Every layer reads only what the user may
see (rule 4): meetings through the conversation access check, workspace content
through membership; the caller cannot hand in text, only references.

The result is XML-tagged blocks plus a manifest: for every block its ref, layer,
source, source id, token count and the segments it rests on. Pass
`context.context_items()` to the gateway, which stores the manifest with the
snapshot. `Switches` turn layers, sources or single items off; what is switched
off never appears.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.auth.models import User
from smriti_backend.context.access import member_workspace_ids, restrict_to_member
from smriti_backend.context.documents import DocumentSource, NoDocuments
from smriti_backend.context.hierarchy import HierarchyBuilder, Node
from smriti_backend.context.models import (
    GlossaryTerm,
    Person,
    PinnedItem,
    PinnedItemType,
    PinnedNote,
    SummaryLevel,
    Workspace,
)
from smriti_backend.context.relevance import NormalizedText, mentions, normalize
from smriti_backend.context.tokens import TokenCounter
from smriti_backend.context.transcript import TranscriptLine, load_transcript
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import scrub_text
from smriti_backend.llm import ContextItem
from smriti_backend.pii.service import redacted_texts
from smriti_backend.search.models import SearchChunk
from smriti_backend.settings import Settings
from smriti_backend.summaries.edits import edited_texts
from smriti_backend.summaries.models import (
    Summary,
    SummaryCitation,
    SummaryItem,
    shown_to_employees,
)

# Retrieved items may take at most this share of the session budget.
RETRIEVED_SHARE = 0.25
# Points of a pinned meeting's summary shown in the workspace layer.
PINNED_SUMMARY_POINTS = 3


class Layer(StrEnum):
    GLOBAL = "global"
    WORKSPACE = "workspace"
    SESSION = "session"


class Source(StrEnum):
    GLOSSARY = "glossary"
    PEOPLE = "people"
    NOTES = "workspace_notes"
    PINNED = "pinned_meetings"
    DOCUMENTS = "documents"
    QUESTION = "question"
    TRANSCRIPT = "meeting_transcript"
    RETRIEVED = "retrieved"


LAYER_OF = {
    Source.GLOSSARY: Layer.GLOBAL,
    Source.PEOPLE: Layer.GLOBAL,
    Source.NOTES: Layer.WORKSPACE,
    Source.PINNED: Layer.WORKSPACE,
    Source.DOCUMENTS: Layer.WORKSPACE,
    Source.QUESTION: Layer.SESSION,
    Source.TRANSCRIPT: Layer.SESSION,
    Source.RETRIEVED: Layer.SESSION,
}
# Section order in the prompt.
ORDER = list(LAYER_OF)


class ContextBudgetError(Exception):
    """Content that may not be cut (a verbatim transcript, a question) does not fit."""


@dataclass(frozen=True)
class Switches:
    """What a request lets into its context. Default: everything the user may see."""

    layers: frozenset[Layer] = frozenset(Layer)
    exclude: frozenset[Source] = frozenset()
    # Only these workspaces (None: all of the user's).
    workspaces: frozenset[uuid.UUID] | None = None
    # Single items by id: a term, person, note, workspace, meeting, segment, ...
    exclude_ids: frozenset[str] = frozenset()
    # Only these meetings (None: any the user may see). Set when the LLM is a cloud
    # provider: only CLOUD_ALLOWED_RECORDINGS (CLAUDE.md rule 1).
    meetings: frozenset[uuid.UUID] | None = None

    def on(self, source: Source) -> bool:
        return LAYER_OF[source] in self.layers and source not in self.exclude

    def allows(self, *ids: object) -> bool:
        return not any(str(i) in self.exclude_ids for i in ids if i is not None)

    def allows_meeting(self, conversation_id: uuid.UUID | None) -> bool:
        if conversation_id is None:
            return True
        return self.allows(conversation_id) and (
            self.meetings is None or conversation_id in self.meetings
        )


@dataclass(frozen=True)
class Budgets:
    global_: int
    workspace: int
    session: int

    @classmethod
    def from_settings(cls, s: Settings) -> "Budgets":
        return cls(s.context_global_tokens, s.context_workspace_tokens, s.context_session_tokens)

    def of(self, layer: Layer) -> int:
        return {
            Layer.GLOBAL: self.global_,
            Layer.WORKSPACE: self.workspace,
            Layer.SESSION: self.session,
        }[layer]


@dataclass(frozen=True)
class Retrieved:
    """An item the caller found (search, embeddings): a reference, not text."""

    kind: str  # transcript_segment | search_chunk | summary_item | pinned_note | document_chunk
    id: str
    score: float | None = None


@dataclass(frozen=True)
class VerbatimLine:
    """A transcript line that must reach the prompt exactly as given (summarization)."""

    ref: str
    segment_id: str
    rendered: str
    text: str


@dataclass(frozen=True)
class SessionInput:
    question: str | None = None
    conversation_id: uuid.UUID | None = None
    # Summarization: exactly these lines of the meeting, never condensed or cut.
    verbatim: Sequence[VerbatimLine] | None = None
    retrieved: Sequence[Retrieved] = ()


@dataclass(frozen=True)
class Block:
    source: Source
    # What it is in Smriti: glossary_term, person, pinned_note, transcript_segment, ...
    kind: str
    source_id: str
    ref: str
    text: str
    tokens: int = 0
    score: float | None = None
    cites: tuple[str, ...] = ()

    @property
    def layer(self) -> Layer:
        return LAYER_OF[self.source]


@dataclass(frozen=True)
class AssembledContext:
    text: str
    blocks: list[Block]
    layer_tokens: dict[Layer, int]
    # lines | chunk | section | meeting | trimmed | verbatim (None: no meeting)
    transcript_level: str | None = None

    def manifest(self) -> list[dict[str, object]]:
        return [
            {
                "ref": b.ref,
                "layer": b.layer.value,
                "source": b.source.value,
                "kind": b.kind,
                "source_id": b.source_id,
                "tokens": b.tokens,
                "cites": list(b.cites),
            }
            for b in self.blocks
        ]

    def context_items(self) -> list[ContextItem]:
        """The manifest as the gateway stores it with the snapshot."""
        return [
            ContextItem(
                b.kind, b.source_id, b.ref, b.score, b.layer.value, b.tokens, b.cites or None
            )
            for b in self.blocks
        ]


def _attrs(**values: object) -> str:
    return "".join(f" {k}={quoteattr(str(v))}" for k, v in values.items() if v not in (None, ""))


def render_sections(blocks: Sequence[Block]) -> str:
    """Blocks grouped into one XML section per source, in prompt order."""
    parts = []
    for source in ORDER:
        items = [b.text for b in blocks if b.source == source]
        if items:
            parts.append(f"<{source.value}>\n" + "\n".join(items) + f"\n</{source.value}>")
    return "\n\n".join(parts)


@dataclass
class _Fit:
    counter: TokenCounter
    budget: int
    blocks: list[Block] = field(default_factory=list)

    def tokens(self, blocks: Sequence[Block] | None = None) -> int:
        text = render_sections(self.blocks if blocks is None else blocks)
        return self.counter.count(text) if text else 0

    def add(self, block: Block) -> bool:
        """Add the block if the layer still fits its budget with it."""
        candidate = [*self.blocks, block]
        if self.tokens(candidate) > self.budget:
            return False
        self.blocks = candidate
        return True


def _dedupe(blocks: Sequence[Block]) -> list[Block]:
    seen_ids: set[tuple[str, str]] = set()
    seen_text: set[str] = set()
    out = []
    for b in blocks:
        key = " ".join(normalize(b.text).basic)
        if (b.kind, b.source_id) in seen_ids or key in seen_text:
            continue
        seen_ids.add((b.kind, b.source_id))
        seen_text.add(key)
        out.append(b)
    return out


class Assembler:
    def __init__(
        self,
        counter: TokenCounter,
        budgets: Budgets,
        *,
        hierarchy: HierarchyBuilder | None = None,
        documents: DocumentSource | None = None,
    ) -> None:
        self._counter = counter
        self._budgets = budgets
        self._hierarchy = hierarchy
        self._documents = documents or NoDocuments()

    # --- the one entry point ----------------------------------------------------

    def assemble(
        self, db: Session, user: User, session: SessionInput, switches: Switches | None = None
    ) -> AssembledContext:
        switches = switches or Switches()
        session_blocks, level, relevant_text = self._session(db, user, session, switches)
        global_blocks = self._global(db, user, relevant_text, switches)
        workspace_blocks = self._workspace(db, user, relevant_text, session, switches)
        blocks = [
            replace(b, tokens=self._counter.count(b.text))
            for b in [*global_blocks, *workspace_blocks, *session_blocks]
        ]
        blocks.sort(key=lambda b: ORDER.index(b.source))  # stable: keeps rank within a source
        layer_tokens = {
            layer: (
                self._counter.count(t)
                if (t := render_sections([b for b in blocks if b.layer == layer]))
                else 0
            )
            for layer in Layer
        }
        for layer, used in layer_tokens.items():
            if used > self._budgets.of(layer):  # _Fit makes this impossible; never send it
                raise ContextBudgetError(f"{layer} layer: {used} tokens over its budget")
        return AssembledContext(render_sections(blocks), blocks, layer_tokens, level)

    # --- session ------------------------------------------------------------------

    def _session(
        self, db: Session, user: User, session: SessionInput, switches: Switches
    ) -> tuple[list[Block], str | None, NormalizedText]:
        fit = _Fit(self._counter, self._budgets.session if Layer.SESSION in switches.layers else 0)
        relevant: list[str] = []
        if session.question and switches.on(Source.QUESTION):
            relevant.append(session.question)
            if not fit.add(
                Block(
                    Source.QUESTION,
                    "question",
                    "question",
                    "Q1",
                    f"<text>{escape(session.question)}</text>",
                )
            ):
                raise ContextBudgetError("the question alone exceeds the session budget")

        transcript_ok = (
            session.conversation_id is not None
            and switches.on(Source.TRANSCRIPT)
            and switches.allows_meeting(session.conversation_id)
        )
        lines: list[TranscriptLine] = []
        if transcript_ok and session.verbatim is None:
            meeting = load_transcript(db, user, session.conversation_id)  # type: ignore[arg-type]
            lines = meeting.lines if meeting else []
            relevant.extend(line.text for line in lines)
        elif transcript_ok and session.verbatim is not None:
            if not self._can_access(db, user, session.conversation_id):  # type: ignore[arg-type]
                raise PermissionError("the user cannot access this meeting")
            relevant.extend(line.text for line in session.verbatim)

        retrieved = (
            self._retrieved(db, user, session, switches) if switches.on(Source.RETRIEVED) else []
        )
        relevant.extend(escape_free(b) for b in retrieved)

        level: str | None = None
        if transcript_ok and session.verbatim is not None:
            for line in session.verbatim:
                block = Block(
                    Source.TRANSCRIPT,
                    "transcript_segment",
                    line.segment_id,
                    line.ref,
                    escape(line.rendered),
                    cites=(line.segment_id,),
                )
                if not fit.add(block):
                    raise ContextBudgetError("the transcript lines exceed the session budget")
            level = "verbatim"
        elif lines:
            # The meeting gets what is left after a capped share for retrieved items.
            reserve = min(
                fit.tokens(retrieved) if retrieved else 0, int(fit.budget * RETRIEVED_SHARE)
            )
            level = self._transcript(
                db, user, session.conversation_id, lines, fit, fit.budget - reserve
            )  # type: ignore[arg-type]

        shown = {b.source_id for b in fit.blocks if b.kind == "transcript_segment"}
        for block in retrieved:
            if block.kind == "transcript_segment" and block.source_id in shown:
                continue  # already in the prompt as a transcript line
            if block.kind == "search_chunk" and shown.issuperset(block.cites):
                continue  # every line of it is already in the prompt
            fit.add(block)
        return fit.blocks, level, normalize("\n".join(relevant))

    def _transcript(
        self,
        db: Session,
        user: User,
        conversation_id: uuid.UUID,
        lines: list[TranscriptLine],
        fit: _Fit,
        budget: int,
    ) -> str:
        """The meeting at the most detailed level that fits `budget`."""
        line_blocks = [
            Block(
                Source.TRANSCRIPT,
                "transcript_segment",
                line.segment_id,
                f"S{i}",
                escape(line.render(f"S{i}")),
                cites=(line.segment_id,),
            )
            for i, line in enumerate(lines, 1)
        ]
        if fit.tokens([*fit.blocks, *line_blocks]) <= budget:
            fit.blocks.extend(line_blocks)
            return "lines"
        if self._hierarchy is not None:
            meeting = load_transcript(db, user, conversation_id)
            if meeting is not None:
                hierarchy = self._hierarchy.get(meeting)
                for summary_level in (
                    SummaryLevel.CHUNK,
                    SummaryLevel.SECTION,
                    SummaryLevel.MEETING,
                ):
                    point_blocks = _point_blocks(hierarchy.level(summary_level), summary_level)
                    if point_blocks and fit.tokens([*fit.blocks, *point_blocks]) <= budget:
                        fit.blocks.extend(point_blocks)
                        return summary_level.value
                # Even the meeting level is too long: its first points that fit.
                cap = _Fit(self._counter, budget, list(fit.blocks))
                for block in _point_blocks(hierarchy.meeting, SummaryLevel.MEETING):
                    cap.add(block)
                fit.blocks = cap.blocks
                return "trimmed"
        cap = _Fit(self._counter, budget, list(fit.blocks))
        for block in line_blocks:
            if not cap.add(block):
                break
        fit.blocks = cap.blocks
        return "trimmed"

    def _retrieved(
        self, db: Session, user: User, session: SessionInput, switches: Switches
    ) -> list[Block]:
        """The caller's references, resolved through the access checks; ranked."""
        refs = [r for r in session.retrieved if switches.allows(r.id)]
        blocks: list[Block] = []
        segment_ids = [_uuid(r.id) for r in refs if r.kind == "transcript_segment"]
        segments = {
            str(s.id): s
            for s in db.scalars(
                restrict_to_accessible(
                    select(TranscriptSegment).where(
                        TranscriptSegment.id.in_([i for i in segment_ids if i])
                    ),
                    user,
                    TranscriptSegment.conversation_id,
                )
            )
        }
        segment_texts = redacted_texts(db, segments.values())
        item_ids = [_uuid(r.id) for r in refs if r.kind == "summary_item"]
        items = {
            str(i.id): i
            for i in db.scalars(
                restrict_to_accessible(
                    select(SummaryItem).where(
                        SummaryItem.id.in_([i for i in item_ids if i]), shown_to_employees()
                    ),
                    user,
                    SummaryItem.conversation_id,
                )
            )
        }
        item_texts = edited_texts(db, [i.id for i in items.values()])  # corrections (14.3)
        note_ids = [_uuid(r.id) for r in refs if r.kind == "pinned_note"]
        notes = {
            str(n.id): n
            for n in db.scalars(
                restrict_to_member(
                    select(PinnedNote).where(PinnedNote.id.in_([i for i in note_ids if i])),
                    user,
                    PinnedNote.workspace_id,
                )
            )
        }
        search_ids = [_uuid(r.id) for r in refs if r.kind == "search_chunk"]
        search_chunks = {
            str(chunk.id): (chunk, title)
            for chunk, title in db.execute(
                restrict_to_accessible(
                    select(SearchChunk, Conversation.title)
                    .join(Conversation, Conversation.id == SearchChunk.conversation_id)
                    .where(SearchChunk.id.in_([i for i in search_ids if i])),
                    user,
                    SearchChunk.conversation_id,
                )
            )
        }
        chunks = {
            c.chunk_id: c
            for c in self._documents.resolve(
                db, user, [r.id for r in refs if r.kind == "document_chunk"]
            )
        }
        citations = _citations(db, list(items))
        for r in sorted(refs, key=lambda r: -(r.score or 0.0)):
            ref = f"R{len(blocks) + 1}"
            if (
                r.kind == "transcript_segment"
                and (s := segments.get(r.id))
                and switches.allows_meeting(s.conversation_id)
            ):
                body, cites = segment_texts[s.id], (r.id,)
            elif (
                r.kind == "search_chunk"
                and (found := search_chunks.get(r.id))
                and switches.allows_meeting(found[0].conversation_id)
            ):
                chunk, title = found
                ref = f"R{len(blocks) + 1}"
                attrs = _attrs(
                    ref=ref,
                    source=r.kind,
                    meeting=title,
                    date=chunk.meeting_date.date().isoformat(),
                    time=_clock(chunk.start_ms),
                    speakers=", ".join(chunk.speakers),
                )
                blocks.append(
                    Block(
                        Source.RETRIEVED,
                        r.kind,
                        r.id,
                        ref,
                        # Older chunks may predate the PII stage: redact on read too.
                        f"<item{attrs}>{escape(scrub_text(chunk.text)[0])}</item>",
                        score=r.score,
                        cites=tuple(chunk.segment_ids),
                    )
                )
                continue
            elif (
                r.kind == "summary_item"
                and (i := items.get(r.id))
                and switches.allows_meeting(i.conversation_id)
            ):
                body, cites = item_texts.get(i.id, i.text), tuple(citations.get(r.id, ()))
            elif (
                r.kind == "pinned_note"
                and (n := notes.get(r.id))
                and switches.allows(n.workspace_id)
            ):
                body, cites = f"{n.title}: {n.body}", ()
            elif (
                r.kind == "document_chunk"
                and (c := chunks.get(r.id))
                and switches.allows(c.document_id)
            ):
                body, cites = c.text, (r.id,)
            else:
                continue  # not visible to this user, switched off, or unknown
            text = f"<item{_attrs(ref=ref, source=r.kind)}>{escape(body)}</item>"
            blocks.append(
                Block(Source.RETRIEVED, r.kind, r.id, ref, text, score=r.score, cites=cites)
            )
        return _dedupe(blocks)

    # --- global -------------------------------------------------------------------

    def _global(
        self, db: Session, user: User, text: NormalizedText, switches: Switches
    ) -> list[Block]:
        """The glossary and people directory of `user`'s organization (plan 22.1)."""
        if Layer.GLOBAL not in switches.layers:
            return []
        ranked: list[tuple[int, int, Block]] = []
        if switches.on(Source.GLOSSARY):
            org_terms = select(GlossaryTerm).where(
                GlossaryTerm.organization_id == user.organization_id
            )
            for term in db.scalars(org_terms):
                found = (
                    mentions(text, [term.term, *term.aliases]) if switches.allows(term.id) else None
                )
                if found:
                    also = f" Also written: {', '.join(term.aliases)}." if term.aliases else ""
                    body = f"{term.expansion}{also}"
                    ranked.append(
                        (
                            found.count,
                            found.first,
                            Block(
                                Source.GLOSSARY,
                                "glossary_term",
                                str(term.id),
                                "",
                                f"<term{_attrs(name=term.term)}>{escape(body)}</term>",
                            ),
                        )
                    )
        if switches.on(Source.PEOPLE):
            org_people = select(Person).where(Person.organization_id == user.organization_id)
            for person in db.scalars(org_people):
                found = (
                    mentions(text, [person.name, *person.aliases])
                    if switches.allows(person.id)
                    else None
                )
                if found:
                    about = ", ".join(
                        x
                        for x in (person.role, f"{person.team} team" if person.team else None)
                        if x
                    )
                    also = f" Also called: {', '.join(person.aliases)}." if person.aliases else ""
                    ranked.append(
                        (
                            found.count,
                            found.first,
                            Block(
                                Source.PEOPLE,
                                "person",
                                str(person.id),
                                "",
                                f"<person{_attrs(name=person.name)}>"
                                f"{escape(about + '.' if about else '')}{escape(also)}</person>",
                            ),
                        )
                    )
        ranked.sort(key=lambda r: (-r[0], r[1]))
        return self._fill(Layer.GLOBAL, [b for _, _, b in ranked], "G")

    # --- workspace ----------------------------------------------------------------

    def _workspace(
        self,
        db: Session,
        user: User,
        text: NormalizedText,
        session: SessionInput,
        switches: Switches,
    ) -> list[Block]:
        if Layer.WORKSPACE not in switches.layers:
            return []
        stmt = restrict_to_member(select(Workspace), user, Workspace.id)
        if switches.workspaces is not None:
            stmt = stmt.where(Workspace.id.in_(switches.workspaces))
        workspaces = {w.id: w for w in db.scalars(stmt) if switches.allows(w.id)}
        if not workspaces:
            return []
        candidates: list[Block] = []
        if switches.on(Source.NOTES):
            session_keys = set(text.keys)
            notes = db.scalars(
                select(PinnedNote)
                .where(
                    PinnedNote.workspace_id.in_(workspaces),
                    PinnedNote.workspace_id.in_(member_workspace_ids(user)),
                )
                .order_by(PinnedNote.updated_at.desc())
            ).all()
            scored = []
            for note in notes:
                if not switches.allows(note.id):
                    continue
                overlap = len(session_keys & set(normalize(f"{note.title} {note.body}").keys))
                attrs = _attrs(workspace=workspaces[note.workspace_id].name, title=note.title)
                block = Block(
                    Source.NOTES,
                    "pinned_note",
                    str(note.id),
                    "",
                    f"<note{attrs}>{escape(note.body)}</note>",
                )
                scored.append((overlap, block))
            scored.sort(key=lambda s: -s[0])  # stable: most recent first among equals
            candidates.extend(b for _, b in scored)
        pins = db.scalars(
            select(PinnedItem)
            .where(
                PinnedItem.workspace_id.in_(workspaces),
                PinnedItem.workspace_id.in_(member_workspace_ids(user)),
            )
            .order_by(PinnedItem.created_at.desc())
        ).all()
        if switches.on(Source.PINNED):
            candidates.extend(self._pinned_meetings(db, user, pins, session, switches))
        if switches.on(Source.DOCUMENTS):
            doc_ids = [
                p.item_id
                for p in pins
                if p.item_type == PinnedItemType.DOCUMENT and switches.allows(p.item_id)
            ]
            for chunk in self._documents.chunks(db, user, doc_ids):
                if switches.allows(chunk.chunk_id, chunk.document_id):
                    candidates.append(
                        Block(
                            Source.DOCUMENTS,
                            "document_chunk",
                            chunk.chunk_id,
                            "",
                            f"<document{_attrs(title=chunk.title)}>{escape(chunk.text)}</document>",
                            score=chunk.score,
                            cites=(chunk.chunk_id,),
                        )
                    )
        return self._fill(Layer.WORKSPACE, _dedupe(candidates), "W")

    def _pinned_meetings(
        self,
        db: Session,
        user: User,
        pins: Sequence[PinnedItem],
        session: SessionInput,
        switches: Switches,
    ) -> list[Block]:
        ids = [
            u for p in pins if p.item_type == PinnedItemType.CONVERSATION if (u := _uuid(p.item_id))
        ]
        ids = [i for i in ids if i != session.conversation_id and switches.allows_meeting(i)]
        conversations = db.scalars(
            restrict_to_accessible(
                select(Conversation).where(Conversation.id.in_(ids)), user, Conversation.id
            )
        ).all()
        by_id = {c.id: c for c in conversations}
        blocks = []
        for cid in ids:
            c = by_id.get(cid)
            if c is None:
                continue  # pinned, but this user cannot open it
            points = db.scalars(
                restrict_to_accessible(
                    select(SummaryItem)
                    .join(Summary, Summary.id == SummaryItem.summary_id)
                    .where(
                        Summary.conversation_id == cid,
                        Summary.transcript_id.in_(current_transcript_ids()),
                        Summary.replaced_at.is_(None),
                        shown_to_employees(),  # evaluator: unsupported items hidden (9.2)
                    )
                    .order_by(SummaryItem.position)
                    .limit(PINNED_SUMMARY_POINTS),
                    user,
                    SummaryItem.conversation_id,
                )
            ).all()
            citations = _citations(db, [str(p.id) for p in points])
            fixed = edited_texts(db, [p.id for p in points])  # people's corrections (14.3)
            body = " ".join(fixed.get(p.id, p.text) for p in points) or "(no summary yet)"
            cites = tuple(s for p in points for s in citations.get(str(p.id), ()))
            blocks.append(
                Block(
                    Source.PINNED,
                    "conversation",
                    str(c.id),
                    "",
                    f"<meeting{_attrs(title=c.title, date=c.created_at.date().isoformat())}>"
                    f"{escape(body)}</meeting>",
                    cites=cites,
                )
            )
        return blocks

    # --- shared -------------------------------------------------------------------

    def _fill(self, layer: Layer, ranked: Sequence[Block], prefix: str) -> list[Block]:
        """Ranked blocks while the layer fits its budget; refs numbered in order."""
        fit = _Fit(self._counter, self._budgets.of(layer))
        for block in ranked:
            ref = f"{prefix}{len(fit.blocks) + 1}"
            fit.add(replace(block, ref=ref, text=_with_ref(block.text, ref)))
        return fit.blocks

    def _can_access(self, db: Session, user: User, conversation_id: uuid.UUID) -> bool:
        stmt = select(Conversation.id).where(Conversation.id == conversation_id)
        return db.scalars(restrict_to_accessible(stmt, user, Conversation.id)).first() is not None


def _with_ref(text: str, ref: str) -> str:
    """Put ref="..." first in a block's opening tag."""
    tag_end = text.index(">") if ">" in text else len(text)
    space = text.find(" ", 0, tag_end)
    cut = space if space != -1 else tag_end
    return f"{text[:cut]} ref={quoteattr(ref)}{text[cut:]}"


def _point_blocks(nodes: Sequence[Node], level: SummaryLevel) -> list[Block]:
    blocks = []
    for node in nodes:
        for i, point in enumerate(node.points):
            ref = f"H{len(blocks) + 1}"
            blocks.append(
                Block(
                    Source.TRANSCRIPT,
                    "context_summary_point",
                    f"{node.id}:{i}",
                    ref,
                    f"<point{_attrs(ref=ref, level=level.value)}>{escape(point.text)}</point>",
                    cites=point.segment_ids,
                )
            )
    return blocks


def _citations(db: Session, item_ids: Sequence[str]) -> dict[str, list[str]]:
    ids = [u for i in item_ids if (u := _uuid(i))]
    out: dict[str, list[str]] = {}
    for item_id, segment_id in db.execute(
        select(SummaryCitation.item_id, SummaryCitation.segment_id)
        .where(SummaryCitation.item_id.in_(ids))
        .order_by(SummaryCitation.position)
    ):
        out.setdefault(str(item_id), []).append(str(segment_id))
    return out


def _clock(ms: int) -> str:
    seconds = ms // 1000
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def escape_free(block: Block) -> str:
    """A block's text without its tags, for relevance matching."""
    import re

    return re.sub(r"<[^>]+>", " ", block.text)


ContextBuilder = Callable[..., AssembledContext]
