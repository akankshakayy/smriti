import uuid
from collections import defaultdict
from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from smriti_backend.access.dependencies import ViewableConversation
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import scrub_optional, scrub_text
from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem, SummaryItemKind

router = APIRouter(tags=["summaries"])


class SummaryItemOut(BaseModel):
    id: uuid.UUID
    kind: SummaryItemKind
    text: str
    # NULL when the transcript does not say: shown as "unknown", never guessed.
    owner: str | None
    due: str | None
    # Transcript segment ids, in the order the item cites them; never empty.
    citations: list[uuid.UUID]
    # The evaluator's verdict (plan 9.2): supported, partial ("check this") or None
    # (not evaluated yet). Unsupported items are never returned.
    verdict: str | None = None
    verdict_reason: str | None = None


class SummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    # The transcript version summarized: the one GET .../segments returns.
    transcript_id: uuid.UUID
    model: str
    prompt_version: str
    created_at: datetime
    items: list[SummaryItemOut] = []
    # Share of items the evaluator found supported by their lines; None until evaluated.
    pass_rate: float | None = None
    evaluated_at: datetime | None = None
    # Items hidden because the evaluator found them unsupported.
    hidden_count: int = 0


@router.get("/conversations/{conversation_id}/summary", response_model=SummaryOut | None)
def get_summary(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> SummaryOut | None:
    """The summary of the current transcript version, or null while there is none."""
    stmt = select(Summary).where(
        Summary.conversation_id == conversation.id,
        Summary.transcript_id.in_(current_transcript_ids()),
    )
    summary = db.scalars(restrict_to_accessible(stmt, user, Summary.conversation_id)).first()

    out: SummaryOut | None = None
    if summary is not None:
        items = db.scalars(
            restrict_to_accessible(
                select(SummaryItem)
                .where(SummaryItem.summary_id == summary.id)  # filtered below (hidden count)
                .order_by(SummaryItem.position),
                user,
                SummaryItem.conversation_id,
            )
        ).all()
        citations: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        rows = db.execute(
            restrict_to_accessible(
                select(SummaryCitation.item_id, SummaryCitation.segment_id)
                .join(SummaryItem, SummaryItem.id == SummaryCitation.item_id)
                .where(SummaryItem.summary_id == summary.id)
                .order_by(SummaryCitation.item_id, SummaryCitation.position),
                user,
                SummaryItem.conversation_id,
            )
        ).all()
        for item_id, segment_id in rows:
            citations[item_id].append(segment_id)
        hidden = [i for i in items if i.verdict == "unsupported"]
        items = [i for i in items if i.verdict != "unsupported"]
        out = SummaryOut.model_validate(summary)
        out.items = [
            SummaryItemOut(
                id=item.id,
                kind=item.kind,
                # No PII in what leaves (plan 6.4; also covers older summaries).
                text=scrub_text(item.text)[0],
                owner=scrub_optional(item.owner),
                due=scrub_optional(item.due),
                citations=citations[item.id],
                verdict=item.verdict,
                verdict_reason=item.verdict_reason,
            )
            for item in items
        ]
        out.hidden_count = len(hidden)

    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="summary",
        resource_id=summary.id if summary else None,
        details={"conversation_id": str(conversation.id), "found": summary is not None},
        request=request,
    )
    db.commit()
    return out
