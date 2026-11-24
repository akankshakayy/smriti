"""GET /search: hybrid search over the meetings the user can access."""

import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from smriti_backend.access.break_glass import audit_reads
from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.guardrails.output import scrub_optional, scrub_text
from smriti_backend.llm.embeddings import EmbeddingGateway, get_embedding_gateway
from smriti_backend.search.service import Filters, Mode, SearchUnavailable, search

router = APIRouter(tags=["search"])

Embeddings = Annotated[EmbeddingGateway | None, Depends(get_embedding_gateway)]


class SearchHitOut(BaseModel):
    chunk_id: uuid.UUID
    conversation_id: uuid.UUID
    conversation_title: str
    meeting_date: datetime
    source: str | None
    start_ms: int
    end_ms: int
    # Display names where a person set one, else the anonymous labels.
    speakers: list[str]
    # What to cite: the transcript segments the chunk is made of.
    segment_ids: list[uuid.UUID]
    text: str
    # The chunk with matched words in [[double brackets]], when keyword search matched.
    highlight: str | None
    score: float
    keyword_rank: int | None
    vector_rank: int | None


class SearchOut(BaseModel):
    query: str
    # The mode that ran: hybrid falls back to keyword if embeddings are unavailable.
    mode: Mode
    note: str | None
    results: list[SearchHitOut]


@router.get("/search", response_model=SearchOut)
def search_chunks(
    user: CurrentUser,
    db: DbSession,
    request: Request,
    settings: AppSettings,
    embeddings: Embeddings,
    q: Annotated[str, Query(min_length=2, max_length=200)],
    mode: Mode = Mode.HYBRID,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    speaker: Annotated[str | None, Query(max_length=200)] = None,
    person_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> SearchOut:
    """Meeting chunks matching `q` by keyword (across Devanagari and Roman spellings)
    and by meaning, fused; only meetings you can access."""
    filters = Filters(date_from, date_to, speaker, person_id, workspace_id, conversation_id)
    try:
        results = search(
            db,
            user,
            q,
            filters=filters,
            mode=mode,
            limit=limit,
            candidates=settings.search_candidates,
            rrf_k=settings.search_rrf_k,
            min_similarity=settings.search_vector_min_similarity,
            embeddings=embeddings,
        )
    except SearchUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    out = SearchOut(
        query=q,
        mode=results.mode,
        note=results.note,
        results=[
            SearchHitOut(
                chunk_id=h.chunk.id,
                conversation_id=h.chunk.conversation_id,
                conversation_title=h.conversation_title,
                meeting_date=h.chunk.meeting_date,
                source=h.chunk.source,
                start_ms=h.chunk.start_ms,
                end_ms=h.chunk.end_ms,
                speakers=h.chunk.speakers,
                segment_ids=[uuid.UUID(s) for s in h.chunk.segment_ids],
                # Chunks built before the PII stage hold raw text: redact on read too.
                text=scrub_text(h.chunk.text)[0],
                highlight=scrub_optional(h.highlight),
                score=h.score,
                keyword_rank=h.keyword_rank,
                vector_rank=h.vector_rank,
            )
            for h in results.hits
        ],
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="search",
        details={
            "query": q,
            "mode": results.mode.value,
            "filters": {k: str(v) for k, v in vars(filters).items() if v is not None},
            "chunk_ids": [str(r.chunk_id) for r in out.results],
        },
        request=request,
    )
    audit_reads(db, user, {r.conversation_id for r in out.results}, via="search", request=request)
    db.commit()
    return out
