"""Meetings transcribed by another model because the Indic worker could not take
them (plan 10.61), for the start-up log `ASR FALLBACKS` and the report: ids, times,
model, reason, audio length and whether people edited them (counts only, never text).

A meeting with edits is not re-run on its own: a new version would hide them from
view until they are carried over (10.62).
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from smriti_backend.actions.models import ActionPoint
from smriti_backend.conversations.corrections import SegmentCorrection
from smriti_backend.conversations.models import Transcript, TranscriptKind
from smriti_backend.speaker_id.models import SpeakerEdit
from smriti_backend.summaries.edits import SummaryItemEdit


def _count(
    db: Session, column: InstrumentedAttribute[uuid.UUID], conversation_id: uuid.UUID
) -> int:
    return db.scalar(select(func.count()).where(column == conversation_id)) or 0


def fallback_meetings(
    db: Session, since: datetime | None = None, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Meetings whose newest raw transcript came from another model for a reason
    other than the licence, transcribed since `since` (default: 14 days)."""
    now = now or datetime.now(UTC)
    since = since or now - timedelta(days=14)
    newest = (
        select(
            Transcript.conversation_id,
            func.max(Transcript.created_at).label("at"),
        )
        .where(Transcript.kind == TranscriptKind.RAW_ASR)
        .group_by(Transcript.conversation_id)
        .subquery()
    )
    rows = db.execute(
        select(Transcript)
        .join(
            newest,
            (newest.c.conversation_id == Transcript.conversation_id)
            & (newest.c.at == Transcript.created_at),
        )
        .where(
            Transcript.kind == TranscriptKind.RAW_ASR,
            Transcript.fallback_reason.is_not(None),
            Transcript.fallback_reason != "not_licensed",
            Transcript.created_at >= since,
        )
        .order_by(Transcript.created_at)
    ).scalars()
    out = []
    for t in rows:
        cid = t.conversation_id
        edits = {
            "line_corrections": _count(db, SegmentCorrection.conversation_id, cid),
            "speaker_edits": _count(db, SpeakerEdit.conversation_id, cid),
            "summary_edits": _count(db, SummaryItemEdit.conversation_id, cid),
            "action_points": _count(db, ActionPoint.origin_conversation_id, cid),
        }
        out.append(
            {
                "conversation_id": str(cid),
                "transcribed_at": t.created_at.isoformat(),
                "provider": t.provider,
                "reason": t.fallback_reason,
                "edited": any(v for k, v in edits.items() if k != "action_points"),
                **edits,
            }
        )
    return out
