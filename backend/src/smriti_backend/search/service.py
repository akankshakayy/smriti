"""Hybrid search over meeting chunks.

- Keyword: Postgres full-text search ('simple' configuration: there is no Hindi
  dictionary) on each chunk's normalized words plus their cross-script keys, and
  pg_trgm word similarity for typos. The query is expanded the way the context
  engine matches names: its words and their romanized keys, plus every spelling
  of a glossary term or person it mentions, so "डीएमटी" finds "DMT" and "मीटिंग"
  finds "meeting" (and back).
- Vector: the query embedded with bge-m3 (through the embedding gateway, on the
  server) against the chunks' vectors (pgvector, cosine, HNSW).
- Hybrid: the two rankings fused with reciprocal rank fusion
  (score = sum of 1 / (k + rank)).

Both paths apply the user's permissions (rule 4) and the filters inside their
SQL, before ranking; nothing is filtered after the fact.
"""

import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import Select, String, cast, desc, func, literal, or_, select, text
from sqlalchemy.orm import Session

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.auth.models import User
from smriti_backend.context.access import member_workspace_ids
from smriti_backend.context.models import GlossaryTerm, Person, PinnedItem, PinnedItemType
from smriti_backend.context.relevance import NormalizedText, mentions, normalize
from smriti_backend.conversations.models import Conversation
from smriti_backend.llm import LLMConfigError, LLMError
from smriti_backend.llm.embeddings import EmbeddingGateway
from smriti_backend.search.models import SearchChunk

logger = logging.getLogger(__name__)

_LEXEME = re.compile(r"^[\wऀ-ॣ०-ॿ]+$")


class Mode(StrEnum):
    HYBRID = "hybrid"
    KEYWORD = "keyword"
    VECTOR = "vector"


class SearchUnavailable(Exception):
    """Vector search was asked for, and the embedding endpoint cannot be reached."""


@dataclass(frozen=True)
class Filters:
    date_from: date | None = None
    date_to: date | None = None  # inclusive
    # A display name or an anonymous label ("Speaker 2", "Me"), exactly.
    speaker: str | None = None
    # A person in the people directory: chunks that mention them or where they speak.
    person_id: uuid.UUID | None = None
    # Meetings pinned in this workspace (the user must be a member).
    workspace_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    # Only these meetings (None: no such limit). The agent's search uses it when the
    # LLM is a cloud provider: only CLOUD_ALLOWED_RECORDINGS (CLAUDE.md rule 1).
    only_conversations: frozenset[uuid.UUID] | None = None


@dataclass(frozen=True)
class Hit:
    chunk: SearchChunk
    conversation_title: str
    score: float
    keyword_rank: int | None
    vector_rank: int | None
    highlight: str | None = None


@dataclass
class Results:
    query: str
    mode: Mode
    hits: list[Hit] = field(default_factory=list)
    # Why vector search did not run, in hybrid mode.
    note: str | None = None


# --- query terms ------------------------------------------------------------------


def _forms(text: NormalizedText) -> list[list[str]]:
    """Each word as written and as a cross-script key (single-word terms)."""
    return [[w] for w in dict.fromkeys([*text.basic, *text.keys]) if _LEXEME.match(w)]


def expand(db: Session, query: str, user: User) -> list[list[str]]:
    """The query's terms: its words and their keys, plus every spelling of a glossary
    term or person of `user`'s organization it mentions (multi-word spellings as
    phrases)."""
    text = normalize(query)
    terms = _forms(text)
    known: list[list[str]] = []
    org = user.organization_id
    for row in db.scalars(select(GlossaryTerm).where(GlossaryTerm.organization_id == org)):
        known.append([row.term, *row.aliases])
    for row in db.scalars(select(Person).where(Person.organization_id == org)):
        known.append([row.name, *row.aliases])
    for names in known:
        if mentions(text, names):
            for name in names:
                form = normalize(name)
                for words in (form.basic, form.keys):
                    if words and all(_LEXEME.match(w) for w in words) and words not in terms:
                        terms.append(words)
    return terms


def tsquery(terms: Sequence[Sequence[str]]) -> str:
    """OR of the terms; a multi-word term is a phrase."""
    parts = []
    for words in terms:
        quoted = ["'" + w.replace("'", "''") + "'" for w in words]
        parts.append(quoted[0] if len(quoted) == 1 else "(" + " <-> ".join(quoted) + ")")
    return " | ".join(parts)


# --- filters and permissions ------------------------------------------------------


def _restrict(stmt: Select[Any], db: Session, user: User, filters: Filters) -> Select[Any]:
    """The user's permissions and the filters, as SQL conditions."""
    stmt = restrict_to_accessible(stmt, user, SearchChunk.conversation_id)
    if filters.conversation_id is not None:
        stmt = stmt.where(SearchChunk.conversation_id == filters.conversation_id)
    if filters.only_conversations is not None:
        stmt = stmt.where(SearchChunk.conversation_id.in_(list(filters.only_conversations)))
    if filters.date_from is not None:
        stmt = stmt.where(
            SearchChunk.meeting_date >= datetime.combine(filters.date_from, time(), UTC)
        )
    if filters.date_to is not None:
        end = datetime.combine(filters.date_to + timedelta(days=1), time(), UTC)
        stmt = stmt.where(SearchChunk.meeting_date < end)
    if filters.speaker:
        stmt = stmt.where(
            or_(
                SearchChunk.speakers.contains([filters.speaker]),
                SearchChunk.speaker_labels.contains([filters.speaker]),
            )
        )
    if filters.workspace_id is not None:
        pinned = select(PinnedItem.item_id).where(
            PinnedItem.workspace_id == filters.workspace_id,
            PinnedItem.workspace_id.in_(member_workspace_ids(user)),
            PinnedItem.item_type == PinnedItemType.CONVERSATION,
        )
        stmt = stmt.where(cast(SearchChunk.conversation_id, String).in_(pinned))
    if filters.person_id is not None:
        person = db.get(Person, filters.person_id)
        if person is None or person.organization_id != user.organization_id:
            return stmt.where(literal(False))
        names = [person.name, *person.aliases]
        spoken = [SearchChunk.speakers.contains([n]) for n in names]
        terms = [
            w
            for n in names
            for f in (normalize(n),)
            for w in (f.basic, f.keys)
            if w and all(_LEXEME.match(x) for x in w)
        ]
        mentioned = (
            SearchChunk.tsv.op("@@")(func.to_tsquery("simple", tsquery(terms)))
            if terms
            else literal(False)
        )
        stmt = stmt.where(or_(mentioned, *spoken))
    return stmt


# --- the two paths -------------------------------------------------------------------


def keyword_ranking(
    db: Session, user: User, query: str, filters: Filters, limit: int
) -> list[uuid.UUID]:
    terms = expand(db, query, user)
    if not terms:
        return []
    tsq = func.to_tsquery("simple", tsquery(terms))
    # Typos, as written (adding the cross-script keys would dilute the trigram score).
    fuzzy = " ".join(normalize(query).basic)
    score = func.ts_rank_cd(SearchChunk.tsv, tsq) + func.word_similarity(
        fuzzy, SearchChunk.search_text
    )
    stmt = (
        select(SearchChunk.id)
        .where(or_(SearchChunk.tsv.op("@@")(tsq), literal(fuzzy).op("<%")(SearchChunk.search_text)))
        .order_by(desc(score), SearchChunk.id)
        .limit(limit)
    )
    return list(db.scalars(_restrict(stmt, db, user, filters)))


def vector_ranking(
    db: Session,
    user: User,
    query: str,
    filters: Filters,
    limit: int,
    embeddings: EmbeddingGateway,
    min_similarity: float = 0.5,
) -> list[uuid.UUID]:
    [vector] = embeddings.embed([query], purpose="search.query")
    distance = SearchChunk.embedding.cosine_distance(vector)
    stmt = (
        select(SearchChunk.id, distance.label("distance"))
        # Nearest neighbours exist whether related or not: keep the related ones.
        .where(SearchChunk.embedding.is_not(None), distance <= 1 - min_similarity)
        .order_by(distance)
        .limit(limit)
    )
    # Filters run inside the index scan: keep scanning until `limit` rows pass them.
    db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    rows = db.execute(_restrict(stmt, db, user, filters)).all()
    return [row.id for row in sorted(rows, key=lambda r: r.distance)]


def fuse(rankings: Sequence[Sequence[uuid.UUID]], k: int) -> dict[uuid.UUID, float]:
    """Reciprocal rank fusion: each list adds 1 / (k + rank) for every item in it."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


# --- the entry point ---------------------------------------------------------------


def search(
    db: Session,
    user: User,
    query: str,
    *,
    filters: Filters | None = None,
    mode: Mode = Mode.HYBRID,
    limit: int = 10,
    candidates: int = 50,
    rrf_k: int = 60,
    min_similarity: float = 0.5,
    embeddings: EmbeddingGateway | None = None,
) -> Results:
    filters = filters or Filters()
    results = Results(query, mode)
    keyword: list[uuid.UUID] = []
    vector: list[uuid.UUID] = []
    if mode in (Mode.HYBRID, Mode.KEYWORD):
        keyword = keyword_ranking(db, user, query, filters, candidates)
    if mode == Mode.HYBRID and embeddings is None:
        # EMBEDDING_PROVIDER=none: keyword search by configuration, not an outage.
        results.mode = Mode.KEYWORD
        results.note = "keyword search only (no embedding model configured)"
    elif mode in (Mode.HYBRID, Mode.VECTOR):
        try:
            if embeddings is None:
                raise LLMConfigError("no embedding gateway configured")
            vector = vector_ranking(
                db, user, query, filters, candidates, embeddings, min_similarity
            )
        except (LLMError, LLMConfigError) as exc:
            if mode == Mode.VECTOR:
                raise SearchUnavailable(str(exc)) from exc
            logger.warning("vector search unavailable, keyword only: %s", exc)
            results.mode = Mode.KEYWORD
            results.note = f"vector search unavailable: {exc}"
    scores = fuse([r for r in (keyword, vector) if r], rrf_k)
    ranked = sorted(scores, key=lambda i: (-scores[i], str(i)))[:limit]
    if not ranked:
        return results

    terms = expand(db, query, user)
    headline = (
        func.ts_headline(
            "simple",
            SearchChunk.text,
            func.to_tsquery("simple", tsquery(terms)),
            "StartSel=[[, StopSel=]], MaxFragments=2, MinWords=5, MaxWords=25",
        )
        if terms
        else literal(None)
    )
    stmt = (
        select(SearchChunk, Conversation.title, headline.label("highlight"))
        .join(Conversation, Conversation.id == SearchChunk.conversation_id)
        .where(SearchChunk.id.in_(ranked))
    )
    rows = {row[0].id: row for row in db.execute(_restrict(stmt, db, user, filters))}
    keyword_rank = {item: r for r, item in enumerate(keyword, start=1)}
    vector_rank = {item: r for r, item in enumerate(vector, start=1)}
    for item in ranked:
        if item not in rows:
            continue
        chunk, title, highlight = rows[item]
        matched = highlight if highlight and "[[" in highlight else None
        results.hits.append(
            Hit(
                chunk,
                title,
                round(scores[item], 6),
                keyword_rank.get(item),
                vector_rank.get(item),
                matched,
            )
        )
    return results
