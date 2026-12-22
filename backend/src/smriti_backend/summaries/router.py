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
from smriti_backend.summaries.speakers import is_anonymous, neutral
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
    # Made with an older prompt that may name anonymous speakers (10.67): editors
    # are offered "Summarize again".
    outdated: bool = False


@router.get("/conversations/{conversation_id}/summary", response_model=SummaryOut | None)
def get_summary(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> SummaryOut | None:
    """The summary of the current transcript version, or null while there is none."""
    stmt = select(Summary).where(
        Summary.conversation_id == conversation.id,
        Summary.transcript_id.in_(current_transcript_ids()),
        Summary.replaced_at.is_(None),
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
                # 10.67: never an anonymous speaker, also in summaries made before.
                text=neutral(scrub_text(corrected.get(item.id, item.text))[0]),
                edited=item.id in corrected,
                owner=None if is_anonymous(item.owner) else scrub_optional(item.owner),
                due=scrub_optional(item.due),
                citations=citations[item.id],
                verdict=item.verdict,
                verdict_reason=item.verdict_reason,
            )
            for item in items
        ]
        out.hidden_count = len(hidden)
        out.outdated = CURRENT_EXTRACT not in summary.prompt_version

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


# --- Summarize again (plan 10.67) ---------------------------------------------------

# The summary prompt that writes no anonymous speakers; older summaries can be redone.
CURRENT_EXTRACT = "summary.extract@8"


class AgainOut(BaseModel):
    queued: int
    # Meetings skipped because a summary is already being made for them.
    busy: int = 0


def _busy(db: DbSession, conversation_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    from smriti_backend.jobs import JobStatus
    from smriti_backend.jobs.models import Job

    return set(
        db.scalars(
            select(Job.conversation_id).where(
                Job.conversation_id.in_(conversation_ids),
                Job.stage.in_(["transcribe", "diarize", "screen", "summarize", "evaluate_summary"]),
                Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
            )
        )
    )


def _queue_again(db: DbSession, user: CurrentUser, conversation_ids: list[uuid.UUID]) -> AgainOut:
    from smriti_backend.jobs import get_job_queue

    busy = _busy(db, conversation_ids)
    queued = 0
    for cid in conversation_ids:
        if cid in busy:
            continue
        get_job_queue().enqueue(
            "summarize",
            {"conversation_id": str(cid), "again": True, "requested_by": str(user.id)},
            session=db,
        )
        queued += 1
    return AgainOut(queued=queued, busy=len(busy))


@router.post(
    "/conversations/{conversation_id}/summary/again", response_model=AgainOut, status_code=202
)
def summarize_again(
    conversation: EditableConversation, user: CurrentUser, db: DbSession, request: Request
) -> AgainOut:
    """A new summary of the current transcript with the current prompt (owners and
    editors). The old one is kept (replaced); items a person edited come along
    unchanged. 409 while the meeting is still being processed."""
    has_summary = db.scalars(
        select(Summary.id).where(
            Summary.conversation_id == conversation.id,
            Summary.transcript_id.in_(current_transcript_ids()),
            Summary.replaced_at.is_(None),
        )
    ).first()
    if has_summary is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This meeting has no summary yet.")
    out = _queue_again(db, user, [conversation.id])
    if not out.queued:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="The summary is already being made: try again soon."
        )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="summary",
        resource_id=conversation.id,
        details={"summarize_again": True},
        request=request,
    )
    db.commit()
    return out


class AgainRecentIn(BaseModel):
    days: int = Field(default=14, ge=1, le=90)


@router.post("/me/summaries/again", response_model=AgainOut, status_code=202)
def summarize_recent_again(
    body: AgainRecentIn, user: CurrentUser, db: DbSession, request: Request
) -> AgainOut:
    """Summarize again my recent meetings (owned or editable, last `days` days) whose
    summary was made with an older prompt."""
    from datetime import UTC, timedelta

    from smriti_backend.access.models import AccessLevel
    from smriti_backend.conversations.models import Conversation

    since = datetime.now(UTC) - timedelta(days=body.days)
    stmt = (
        select(Summary.conversation_id)
        .join(Conversation, Conversation.id == Summary.conversation_id)
        .where(
            Conversation.created_at >= since,
            Summary.transcript_id.in_(current_transcript_ids()),
            Summary.replaced_at.is_(None),
            ~Summary.prompt_version.contains(CURRENT_EXTRACT),
        )
    )
    ids = list(
        db.scalars(
            restrict_to_accessible(stmt, user, Summary.conversation_id, AccessLevel.EDITOR)
        ).unique()
    )
    out = _queue_again(db, user, ids)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="summary",
        details={
            "summarize_again": True,
            "days": body.days,
            "queued": out.queued,
            "busy": out.busy,
        },
        request=request,
    )
    db.commit()
    return out
