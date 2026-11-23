"""GET /sources: the cited lines behind a summary item, an action point or an
answer (plan 14.2, the "why" panel). Only lines the caller may see (rule 4, in
SQL), in the redacted view, with the speaker's display name and the time; audited.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.access import break_glass
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.models import Conversation, SpeakerName, TranscriptSegment
from smriti_backend.pii.service import redacted_texts

router = APIRouter(tags=["conversations"])
MAX_IDS = 100


class SourceLineOut(BaseModel):
    segment_id: uuid.UUID
    conversation_id: uuid.UUID
    conversation_title: str
    start_ms: int
    end_ms: int
    # A display name an editor set, else the anonymous label.
    speaker: str | None
    source: str | None
    text: str


@router.get("/sources", response_model=list[SourceLineOut])
def sources(
    user: CurrentUser,
    db: DbSession,
    request: Request,
    segment_ids: Annotated[list[uuid.UUID], Query(max_length=MAX_IDS)],
) -> list[SourceLineOut]:
    """The given segments, in the order asked, leaving out any the caller may not see."""
    rows = db.execute(
        restrict_to_accessible(
            select(TranscriptSegment, Conversation.title, SpeakerName.display_name)
            .join(Conversation, Conversation.id == TranscriptSegment.conversation_id)
            .outerjoin(
                SpeakerName,
                (SpeakerName.conversation_id == TranscriptSegment.conversation_id)
                & (SpeakerName.speaker_label == TranscriptSegment.speaker_label),
            )
            .where(TranscriptSegment.id.in_(segment_ids)),
            user,
            TranscriptSegment.conversation_id,
        )
    ).all()
    texts = redacted_texts(db, [r[0] for r in rows])
    by_id = {r[0].id: r for r in rows}
    out = []
    for sid in dict.fromkeys(segment_ids):
        if sid not in by_id:
            continue
        seg, title, name = by_id[sid]
        out.append(
            SourceLineOut(
                segment_id=seg.id,
                conversation_id=seg.conversation_id,
                conversation_title=title,
                start_ms=seg.start_ms,
                end_ms=seg.end_ms,
                speaker=name or seg.speaker_label,
                source=seg.source.value if seg.source else None,
                text=texts[seg.id],
            )
        )
    break_glass.audit_reads(
        db, user, {o.conversation_id for o in out}, via="sources", request=request
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="sources",
        details={"asked": len(segment_ids), "shown": [str(o.segment_id) for o in out]},
        request=request,
    )
    db.commit()
    return out
