"""The tools agents can use today. Each one enforces the acting user's
permissions in its own query (rule 4) and writes the audit log (rule 5)."""

import uuid
from datetime import date

from pydantic import BaseModel, Field
from sqlalchemy import select

from smriti_backend.access.break_glass import audit_reads
from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.agent.tools import RiskLevel, ToolContext, tool
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.cloud import llm_cloud_scope
from smriti_backend.conversations.models import Conversation
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import scrub_text
from smriti_backend.llm.embeddings import EmbeddingGateway, get_embedding_gateway
from smriti_backend.search.service import Filters, search
from smriti_backend.settings import get_settings
from smriti_backend.summaries.edits import edited_texts
from smriti_backend.summaries.models import (
    Summary,
    SummaryCitation,
    SummaryItem,
    shown_to_employees,
)
from smriti_backend.summaries.speakers import is_anonymous, neutral


class ToolPermissionError(Exception):
    """The acting user may not do this (reported without revealing whether the
    thing exists)."""


class SearchArgs(BaseModel):
    query: str = Field(
        min_length=2, max_length=200, description="What to look for, in any language"
    )
    limit: int = Field(default=10, ge=1, le=50)
    date_from: date | None = Field(default=None, description="Meetings on or after (YYYY-MM-DD)")
    date_to: date | None = Field(default=None, description="Meetings on or before (YYYY-MM-DD)")
    speaker: str | None = Field(default=None, description="Exact speaker name or label")
    conversation_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None
    # Only these meetings (None: every meeting the user may open).
    conversation_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)


def _only(
    cloud: frozenset[uuid.UUID] | None, asked: list[uuid.UUID] | None
) -> frozenset[uuid.UUID] | None:
    """Both limits at once: a cloud LLM's allowed meetings and the meetings asked for."""
    if asked is None:
        return cloud
    return frozenset(asked) if cloud is None else cloud & frozenset(asked)


# Tests replace this with a fake; in production, the server's bge-m3.
def _embeddings() -> EmbeddingGateway | None:
    return get_embedding_gateway()


@tool(
    "search_transcripts",
    "Search the meetings the user can access, by keyword (Devanagari and Roman "
    "spellings match) and by meaning. Returns passages with their meeting, time, "
    "speakers and the segment ids to cite.",
    SearchArgs,
    RiskLevel.READ,
)
def search_transcripts(ctx: ToolContext, args: SearchArgs) -> list[dict[str, object]]:
    settings = get_settings()
    filters = Filters(
        args.date_from,
        args.date_to,
        args.speaker,
        None,
        args.workspace_id,
        args.conversation_id,
        # What this tool finds goes to the agent's LLM: with a cloud LLM, only the
        # meetings allowed for it (CLAUDE.md rule 1), as a SQL condition.
        only_conversations=_only(llm_cloud_scope(settings, ctx.db), args.conversation_ids),
    )
    results = search(
        ctx.db,
        ctx.user,
        args.query,
        filters=filters,
        limit=args.limit,
        candidates=settings.search_candidates,
        rrf_k=settings.search_rrf_k,
        min_similarity=settings.search_vector_min_similarity,
        embeddings=_embeddings(),
    )
    record(
        ctx.db,
        actor_id=ctx.user.id,
        action=AuditAction.READ,
        resource_type="search",
        details={
            "via": "agent tool",
            "query": args.query,
            "mode": results.mode.value,
            "chunk_ids": [str(h.chunk.id) for h in results.hits],
        },
    )
    audit_reads(
        ctx.db, ctx.user, {h.chunk.conversation_id for h in results.hits}, via="agent tool search"
    )
    return [
        {
            "chunk_id": str(h.chunk.id),
            "conversation_id": str(h.chunk.conversation_id),
            "conversation_title": h.conversation_title,
            "meeting_date": h.chunk.meeting_date.date().isoformat(),
            "start_ms": h.chunk.start_ms,
            "end_ms": h.chunk.end_ms,
            "speakers": h.chunk.speakers,
            "segment_ids": h.chunk.segment_ids,
            "text": scrub_text(h.chunk.text)[0],  # older chunks may predate the PII stage
        }
        for h in results.hits
    ]


class ConversationArgs(BaseModel):
    conversation_id: uuid.UUID


@tool(
    "get_summary",
    "The summary, decisions, commitments and action items of one meeting, each with "
    "the segment ids it cites.",
    ConversationArgs,
    RiskLevel.READ,
)
def get_summary(ctx: ToolContext, args: ConversationArgs) -> dict[str, object]:
    stmt = select(Summary).where(
        Summary.conversation_id == args.conversation_id,
        Summary.transcript_id.in_(current_transcript_ids()),
        Summary.replaced_at.is_(None),
    )
    scope = llm_cloud_scope(get_settings(), ctx.db)
    if scope is not None:  # a cloud LLM sees only allowed meetings (rule 1)
        stmt = stmt.where(Summary.conversation_id.in_(list(scope)))
    summary = ctx.db.scalars(
        restrict_to_accessible(stmt, ctx.user, Summary.conversation_id)
    ).first()
    if summary is None:
        # No access, no such meeting, or no summary yet: indistinguishable.
        return {"found": False}
    items = ctx.db.scalars(
        restrict_to_accessible(
            select(SummaryItem)
            .where(SummaryItem.summary_id == summary.id, shown_to_employees())
            .order_by(SummaryItem.position),
            ctx.user,
            SummaryItem.conversation_id,
        )
    ).all()
    corrected = edited_texts(ctx.db, [i.id for i in items])  # people's corrections (14.3)
    citations: dict[uuid.UUID, list[str]] = {}
    for item_id, segment_id in ctx.db.execute(
        select(SummaryCitation.item_id, SummaryCitation.segment_id)
        .where(SummaryCitation.item_id.in_([i.id for i in items]))
        .order_by(SummaryCitation.position)
    ):
        citations.setdefault(item_id, []).append(str(segment_id))
    record(
        ctx.db,
        actor_id=ctx.user.id,
        action=AuditAction.READ,
        resource_type="summary",
        resource_id=summary.id,
        details={"via": "agent tool", "conversation_id": str(args.conversation_id)},
    )
    return {
        "found": True,
        "items": [
            {
                "kind": i.kind.value,
                "text": neutral(corrected.get(i.id, i.text)),  # 10.67
                "owner": "to be confirmed" if not i.owner or is_anonymous(i.owner) else i.owner,
                "due": i.due or "unknown",
                "citations": citations.get(i.id, []),
            }
            for i in items
        ],
    }


class RenameArgs(BaseModel):
    conversation_id: uuid.UUID
    title: str = Field(min_length=1, max_length=200)


@tool(
    "rename_conversation",
    "Change a meeting's title (the user must be able to edit it).",
    RenameArgs,
    RiskLevel.WRITE,
)
def rename_conversation(ctx: ToolContext, args: RenameArgs) -> dict[str, object]:
    stmt = select(Conversation).where(Conversation.id == args.conversation_id)
    conversation = ctx.db.scalars(
        restrict_to_accessible(
            stmt, ctx.user, Conversation.id, AccessLevel.EDITOR
        ).with_for_update()
    ).first()
    if conversation is None:
        raise ToolPermissionError("conversation not found or not editable by this user")
    old = conversation.title
    conversation.title = args.title
    record(
        ctx.db,
        actor_id=ctx.user.id,
        action=AuditAction.EDIT,
        resource_type="conversation",
        resource_id=conversation.id,
        details={"via": "agent tool", "title": {"from": old, "to": args.title}},
    )
    return {"conversation_id": str(conversation.id), "title": args.title}
