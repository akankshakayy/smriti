"""Minutes missing from a recording (plan 12.10), reported by the web recorder.

POST /conversations/{id}/recording/gaps: when recording stopped getting sound and, once it
runs again, when. The same start again updates the end. Editors; audited with times only."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from smriti_backend.access.dependencies import EditableConversation
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.recordings.models import RecordingGap
from smriti_backend.recordings.router import open_part

router = APIRouter(tags=["recordings"])
MAX_GAPS = 200
LONGEST = timedelta(days=2)


class GapIn(BaseModel):
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    reason: Literal["slept", "no_sound", "stopped"]


class GapOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    started_at: datetime
    ended_at: datetime | None
    reason: str


def gaps_of(db: Session, conversation_id: uuid.UUID) -> list[GapOut]:
    """For a meeting the caller has already checked access to."""
    rows = db.scalars(
        select(RecordingGap)
        .where(RecordingGap.conversation_id == conversation_id)
        .order_by(RecordingGap.started_at)
    )
    return [GapOut.model_validate(r) for r in rows]


@router.post("/conversations/{conversation_id}/recording/gaps", response_model=list[GapOut])
def report_gap(
    body: GapIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> list[GapOut]:
    end = body.ended_at or body.started_at
    now = datetime.now(UTC)
    if not body.started_at <= end <= now + timedelta(minutes=10) or end - body.started_at > LONGEST:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="these times cannot be")
    known = {g.started_at for g in gaps_of(db, conversation.id)}
    if body.started_at not in known and len(known) >= MAX_GAPS:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="too many gaps")
    stmt = insert(RecordingGap).values(
        id=uuid.uuid4(),
        conversation_id=conversation.id,
        part=open_part(conversation),
        started_at=body.started_at,
        ended_at=body.ended_at,
        reason=body.reason,
    )
    if body.ended_at is not None:  # a late first report never takes the end away
        stmt = stmt.on_conflict_do_update(
            constraint="uq_recording_gap", set_={"ended_at": body.ended_at}
        )
    else:
        stmt = stmt.on_conflict_do_nothing(constraint="uq_recording_gap")
    db.execute(stmt)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="recording_gap",
        resource_id=conversation.id,
        details={
            "started_at": body.started_at.isoformat(),
            "ended_at": body.ended_at.isoformat() if body.ended_at else None,
            "reason": body.reason,
        },
        request=request,
    )
    db.commit()
    return gaps_of(db, conversation.id)
