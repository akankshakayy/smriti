"""Endpoints for correcting transcript lines in place (plan 14.3); the model and
rules are in `conversations.corrections`."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.access.dependencies import EditableConversation
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.corrections import correct, corrected_texts
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import get_job_queue
from smriti_backend.pii.service import redacted_texts
from smriti_backend.scripts_view.queue import request_romanize
from smriti_backend.search.reindex import request_reindex
from smriti_backend.telemetry import Event, EventType
from smriti_backend.telemetry.router import Telemetry

MAX_LINE_CHARS = 5000

router = APIRouter(tags=["conversations"])


class CorrectionIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_LINE_CHARS)


class EditableLineOut(BaseModel):
    segment_id: uuid.UUID
    # Unredacted: only editors get here, and they correct the real words.
    text: str
    edited: bool


def _current_line(
    db: Session, conversation_id: uuid.UUID, segment_id: uuid.UUID
) -> TranscriptSegment:
    segment = db.scalars(
        select(TranscriptSegment).where(
            TranscriptSegment.id == segment_id,
            TranscriptSegment.conversation_id == conversation_id,
            TranscriptSegment.transcript_id.in_(current_transcript_ids()),
        )
    ).first()
    if segment is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="line not found in the current transcript"
        )
    return segment


@router.get(
    "/conversations/{conversation_id}/segments/{segment_id}/editable",
    response_model=EditableLineOut,
)
def editable_line(
    conversation: EditableConversation,
    segment_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> EditableLineOut:
    """The line's text to correct, unredacted (owner and editors only; audited)."""
    segment = _current_line(db, conversation.id, segment_id)
    corrections = corrected_texts(db, [segment.id])
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="transcript_line",
        resource_id=segment.id,
        details={"conversation_id": str(conversation.id), "view": "raw", "for": "edit"},
        request=request,
    )
    db.commit()
    return EditableLineOut(
        segment_id=segment.id,
        text=corrections.get(segment.id, segment.text),
        edited=segment.id in corrections,
    )


class CorrectedLineOut(BaseModel):
    segment_id: uuid.UUID
    # The redacted view of the corrected line, as the transcript shows it.
    text: str
    edited: bool
    changed: bool


@router.patch(
    "/conversations/{conversation_id}/segments/{segment_id}", response_model=CorrectedLineOut
)
def correct_line(
    conversation: EditableConversation,
    segment_id: uuid.UUID,
    body: CorrectionIn,
    user: CurrentUser,
    db: DbSession,
    request: Request,
    telemetry: Telemetry,
) -> CorrectedLineOut:
    """Correct one line of the current transcript (owner and editors). Adds to the
    corrected version, re-indexes search, audits, and sends `transcript_edited`
    telemetry with the redacted text before and after (edit distance)."""
    segment = _current_line(db, conversation.id, segment_id)
    text = body.text.strip()
    if not text:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="the line is empty")
    before_shown = redacted_texts(db, [segment])[segment.id]
    row = correct(db, segment, text, user.id)
    if row is not None:
        record(
            db,
            actor_id=user.id,
            action=AuditAction.EDIT,
            resource_type="transcript_line",
            resource_id=segment.id,
            details={
                "conversation_id": str(conversation.id),
                "correction_id": str(row.id),
                "corrected_version": str(row.transcript_id),
                "before_chars": len(row.before_text),
                "after_chars": len(row.text),
            },
            request=request,
        )
        request_reindex(db, get_job_queue(), conversation.id)  # search sees the new words
        request_romanize(db, get_job_queue(), conversation.id)  # and the Roman view (10.29)
    after_shown = redacted_texts(db, [segment])[segment.id]
    db.commit()
    if row is not None:
        telemetry.emit(
            Event(
                EventType.TRANSCRIPT_EDITED,
                user.id,
                conversation_id=conversation.id,
                resource_type="transcript_segment",
                resource_id=str(segment.id),
                before=before_shown,
                after=after_shown,
                properties={"source": segment.source.value if segment.source else None},
            )
        )
    return CorrectedLineOut(
        segment_id=segment.id,
        text=after_shown,
        edited=row is not None or segment.id in corrected_texts(db, [segment.id]),
        changed=row is not None,
    )
