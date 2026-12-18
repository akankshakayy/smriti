"""Is the Indic worker up? Outages recorded, admins alerted (plan 10.61).

The app's worker calls `check_workers` every minute. For every organization with a
transcription service token, the worker is down when none of its tokens called in
within INDIC_WORKER_ALIVE_SECONDS. The first check that finds it down opens a
`transcription_worker_outages` row (from the last time it was heard) and sends every
admin of the organization an `indic_worker_down` notification; the first check that
finds it back closes the row and sends `indic_worker_back` with how long it was down
and how many meetings were transcribed by another model meanwhile. Each change is
audited and logged (`INDIC WORKER DOWN` / `INDIC WORKER BACK`, numbers only).

`health` is what the app shows: up, down since when, or not used.
"""

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import DateTime, ForeignKey, Integer, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.db import Base
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.remote_asr.models import ServiceToken
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)

SCOPE = "transcription"


class TranscriptionWorkerOutage(Base):
    __tablename__ = "transcription_worker_outages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    # When the worker was last heard before the outage (else when it was noticed).
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    noticed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Meetings whose transcript came from another model while it was down.
    other_model_meetings: Mapped[int | None] = mapped_column(Integer)


@dataclass(frozen=True)
class Health:
    # "up", "down" or "not_used" (no transcription worker for this organization).
    state: str
    down_since: datetime | None = None


def _tokens(db: Session, organization_id: uuid.UUID | None = None) -> list[ServiceToken]:
    stmt = select(ServiceToken).where(
        ServiceToken.scope == SCOPE, ServiceToken.revoked_at.is_(None)
    )
    if organization_id is not None:
        stmt = stmt.where(ServiceToken.organization_id == organization_id)
    return list(db.scalars(stmt))


def _open_outage(db: Session, organization_id: uuid.UUID) -> TranscriptionWorkerOutage | None:
    return db.scalar(
        select(TranscriptionWorkerOutage)
        .where(
            TranscriptionWorkerOutage.organization_id == organization_id,
            TranscriptionWorkerOutage.ended_at.is_(None),
        )
        .order_by(TranscriptionWorkerOutage.started_at.desc())
        .limit(1)
    )


def _alive(tokens: list[ServiceToken], now: datetime, settings: Settings) -> bool:
    since = now - timedelta(seconds=settings.indic_worker_alive_seconds)
    return any(t.last_seen_at is not None and t.last_seen_at >= since for t in tokens)


def health(db: Session, organization_id: uuid.UUID, settings: Settings) -> Health:
    tokens = _tokens(db, organization_id)
    if not tokens:
        return Health("not_used")
    now = datetime.now(UTC)
    if _alive(tokens, now, settings):
        return Health("up")
    outage = _open_outage(db, organization_id)
    if outage is not None:
        return Health("down", outage.started_at)
    seen = [t.last_seen_at for t in tokens if t.last_seen_at is not None]
    return Health("down", max(seen) if seen else None)


def other_model_meetings(
    db: Session, organization_id: uuid.UUID, start: datetime, end: datetime
) -> int:
    """Meetings of the organization that got a raw transcript from another model
    because the Indic worker could not take them, between `start` and `end`."""
    from smriti_backend.conversations.models import Conversation, Transcript, TranscriptKind

    return (
        db.scalar(
            select(func.count(func.distinct(Transcript.conversation_id)))
            .join(Conversation, Conversation.id == Transcript.conversation_id)
            .where(
                Conversation.organization_id == organization_id,
                Transcript.kind == TranscriptKind.RAW_ASR,
                Transcript.fallback_reason.is_not(None),
                Transcript.fallback_reason != "not_licensed",
                Transcript.created_at >= start,
                Transcript.created_at <= end,
            )
        )
        or 0
    )


def check_workers(db: Session, settings: Settings, now: datetime | None = None) -> list[str]:
    """Open or close outages for every organization with a transcription worker
    (in the caller's transaction). Returns the events, e.g. ["down"]."""
    now = now or datetime.now(UTC)
    by_org: dict[uuid.UUID, list[ServiceToken]] = {}
    for token in _tokens(db):
        by_org.setdefault(token.organization_id, []).append(token)
    events = []
    for org_id, tokens in by_org.items():
        outage = _open_outage(db, org_id)
        alive = _alive(tokens, now, settings)
        if not alive and outage is None:
            seen = [t.last_seen_at for t in tokens if t.last_seen_at is not None]
            started = max(seen) if seen else now
            outage = TranscriptionWorkerOutage(
                organization_id=org_id, started_at=started, noticed_at=now
            )
            db.add(outage)
            db.flush()
            payload = {"down_since": started.isoformat(), "outage_id": str(outage.id)}
            notify_admins(db, "indic_worker_down", payload, organization_id=org_id)
            record(
                db,
                actor_id=None,
                action=AuditAction.EDIT,
                resource_type="transcription_worker",
                resource_id=outage.id,
                details={"event": "down", "down_since": started.isoformat()},
            )
            logger.error("INDIC WORKER DOWN %s", json.dumps(payload))
            events.append("down")
        elif alive and outage is not None:
            outage.ended_at = now
            outage.other_model_meetings = other_model_meetings(db, org_id, outage.started_at, now)
            minutes = round((now - outage.started_at).total_seconds() / 60)
            payload = {
                "down_since": outage.started_at.isoformat(),
                "back_at": now.isoformat(),
                "minutes": minutes,
                "other_model_meetings": outage.other_model_meetings,
                "outage_id": str(outage.id),
            }
            notify_admins(db, "indic_worker_back", payload, organization_id=org_id)
            record(
                db,
                actor_id=None,
                action=AuditAction.EDIT,
                resource_type="transcription_worker",
                resource_id=outage.id,
                details={"event": "back", **{k: v for k, v in payload.items() if k != "outage_id"}},
            )
            logger.warning("INDIC WORKER BACK %s", json.dumps(payload))
            events.append("back")
    return events
