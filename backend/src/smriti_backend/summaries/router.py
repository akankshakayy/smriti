import uuid
from collections import defaultdict
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import scrub_optional, scrub_text
from smriti_backend.summaries.edits import SummaryItemEdit, edited_texts
from smriti_backend.summaries.models import (
    Summary,
    SummaryCitation,
    SummaryItem,
    SummaryItemKind,
    shown_to_employees,
)
from smriti_backend.telemetry import Event, EventType
from smriti_backend.telemetry.router import Telemetry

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
    # A person corrected the wording (plan 14.3); `text` is the corrected text.
    edited: bool = False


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
        corrected = edited_texts(db, [i.id for i in items])
        out = SummaryOut.model_validate(summary)
        out.items = [
            SummaryItemOut(
                id=item.id,
                kind=item.kind,
                # No PII in what leaves (plan 6.4; also covers older summaries).
                text=scrub_text(corrected.get(item.id, item.text))[0],
                edited=item.id in corrected,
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


class ItemEditIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class ItemEditOut(BaseModel):
    id: uuid.UUID
    text: str
    edited: bool
    changed: bool


@router.patch(
    "/conversations/{conversation_id}/summary/items/{item_id}", response_model=ItemEditOut
)
def edit_summary_item(
    conversation: EditableConversation,
    item_id: uuid.UUID,
    body: ItemEditIn,
    user: CurrentUser,
    db: DbSession,
    request: Request,
    telemetry: Telemetry,
) -> ItemEditOut:
    """Correct a summary item's wording in place (owner and editors; plan 14.3). The
    item and its citations stay; the correction is kept with the text before it,
    audited, and sent as `summary_item_edited` telemetry (edit distance)."""
    item = db.scalars(
        select(SummaryItem).where(
            SummaryItem.id == item_id,
            SummaryItem.conversation_id == conversation.id,
            shown_to_employees(),
        )
    ).first()
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="summary item not found")
    before = scrub_text(edited_texts(db, [item.id]).get(item.id, item.text))[0]
    text = scrub_text(body.text.strip())[0]  # no PII is stored in generated text (6.4)
    if not text:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="the item is empty")
    changed = text != before
    if changed:
        db.add(
            SummaryItemEdit(
                item_id=item.id,
                conversation_id=conversation.id,
                before_text=before,
                text=text,
                edited_by=user.id,
            )
        )
        record(
            db,
            actor_id=user.id,
            action=AuditAction.EDIT,
            resource_type="summary_item",
            resource_id=item.id,
            details={
                "conversation_id": str(conversation.id),
                "before_chars": len(before),
                "after_chars": len(text),
            },
            request=request,
        )
        db.commit()
        telemetry.emit(
            Event(
                EventType.SUMMARY_ITEM_EDITED,
                user.id,
                conversation_id=conversation.id,
                resource_type="summary_item",
                resource_id=str(item.id),
                before=before,
                after=text,
                properties={"kind": item.kind.value},
            )
        )
    edited = changed or item.id in edited_texts(db, [item.id])
    return ItemEditOut(id=item.id, text=text, edited=edited, changed=changed)
