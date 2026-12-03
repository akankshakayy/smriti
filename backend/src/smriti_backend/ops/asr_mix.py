"""Which recognizer transcribed recent meetings (plan 10.28): numbers only.

For every meeting whose newest raw transcript was made in the last `days` days, that
version's provider, and for fallbacks the reason (`worker_down`, `not_licensed`, ...).
On the Status page and logged by the supervisor at start-up (`ASR MIX {json}`).
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.conversations.models import Transcript, TranscriptKind

DAYS = 14


def asr_mix(db: Session, days: int = DAYS, now: datetime | None = None) -> dict[str, Any]:
    since = (now or datetime.now(UTC)) - timedelta(days=days)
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
        select(Transcript.provider, Transcript.fallback_reason)
        .join(
            newest,
            (newest.c.conversation_id == Transcript.conversation_id)
            & (newest.c.at == Transcript.created_at),
        )
        .where(Transcript.kind == TranscriptKind.RAW_ASR, newest.c.at >= since)
    ).all()
    providers: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for provider, reason in rows:
        providers[provider or "unknown"] = providers.get(provider or "unknown", 0) + 1
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
    return {
        "days": days,
        "meetings": len(rows),
        "providers": providers,
        "fallback_reasons": reasons,
    }
