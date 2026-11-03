"""The tools agents can use today. Each one enforces the acting user's
permissions in its own query (rule 4) and writes the audit log (rule 5)."""

import uuid

from pydantic import BaseModel, Field
from sqlalchemy import select

from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.agent.tools import RiskLevel, ToolContext, tool
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem


class ToolPermissionError(Exception):
    """The acting user may not do this (reported without revealing whether the
    thing exists)."""


def _like(q: str) -> str:
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class SearchArgs(BaseModel):
    query: str = Field(min_length=2, max_length=200, description="Words to look for")
    limit: int = Field(default=10, ge=1, le=50)


@tool(
    "search_transcripts",
    "Keyword search over the transcripts of meetings the user can access. Returns "
    "matching lines with their segment ids (cite them).",
    SearchArgs,
    RiskLevel.READ,
)
def search_transcripts(ctx: ToolContext, args: SearchArgs) -> list[dict[str, object]]:
    stmt = (
        select(TranscriptSegment)
        .where(
            TranscriptSegment.text.ilike(_like(args.query), escape="\\"),
            TranscriptSegment.transcript_id.in_(current_transcript_ids()),
        )
        .order_by(TranscriptSegment.conversation_id, TranscriptSegment.start_ms)
        .limit(args.limit)
    )
    segments = ctx.db.scalars(
        restrict_to_accessible(stmt, ctx.user, TranscriptSegment.conversation_id)
    ).all()
    record(
        ctx.db,
        actor_id=ctx.user.id,
        action=AuditAction.READ,
        resource_type="search",
        details={
            "via": "agent tool",
            "query": args.query,
            "segment_ids": [str(s.id) for s in segments],
        },
    )
    return [
        {
            "segment_id": str(s.id),
            "conversation_id": str(s.conversation_id),
            "start_ms": s.start_ms,
            "speaker_label": s.speaker_label,
            "text": s.text,
        }
        for s in segments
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
    )
    summary = ctx.db.scalars(
        restrict_to_accessible(stmt, ctx.user, Summary.conversation_id)
    ).first()
    if summary is None:
        # No access, no such meeting, or no summary yet: indistinguishable.
        return {"found": False}
    items = ctx.db.scalars(
        restrict_to_accessible(
            select(SummaryItem)
            .where(SummaryItem.summary_id == summary.id)
            .order_by(SummaryItem.position),
            ctx.user,
            SummaryItem.conversation_id,
        )
    ).all()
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
                "text": i.text,
                "owner": i.owner or "unknown",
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
