"""Which speech recognizers a meeting can use right now, and why not (plan 10.61).

Indic-Transcribe (`indic_worker`) is the default wherever it is first in the chain.
Each selectable provider (ASR_PROVIDERS + ASR_EXTRA_PROVIDERS) is listed with
`available` and, when it is not, the reason in plain words:

- indic_worker: the meeting's organization must be the operator (licence: Eko's own
  use only) and its worker must have called in within INDIC_WORKER_ALIVE_SECONDS;
- sarvam: a cloud provider, development only and only for allowed meetings (rule 1);
- faster_whisper: on premises, always.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from smriti_backend import cloud
from smriti_backend.conversations.models import Conversation
from smriti_backend.orgs.config import operator
from smriti_backend.remote_asr.health import health
from smriti_backend.settings import Settings

LABELS = {
    "indic_worker": "Indic-Transcribe",
    "sarvam": "Sarvam",
    "faster_whisper": "faster-whisper",
}


@dataclass(frozen=True)
class ModelChoice:
    provider: str
    label: str
    available: bool
    default: bool
    reason: str | None = None
    # indic_worker: down since (meetings wait for it).
    down_since: datetime | None = None
    cloud: bool = False


def label(provider: str | None) -> str:
    return LABELS.get(provider or "", provider or "unknown")


def _indic(
    db: Session, meeting: Conversation, settings: Settings
) -> tuple[bool, str | None, datetime | None]:
    if meeting.organization_id != operator(db).id:
        return False, "Licensed for Eko's own meetings only", None
    h = health(db, meeting.organization_id, settings)
    if h.state == "up":
        return True, None, None
    if h.state == "not_used":
        return False, "No Indic worker is set up", None
    return False, "The Indic worker is down", h.down_since


def _sarvam(db: Session, meeting: Conversation, settings: Settings) -> str | None:
    if not cloud.is_development(settings):
        return "Cloud models are allowed only in development"
    try:
        cloud.check_allowed(
            settings, {meeting.id}, what="Sarvam", allowed=cloud.allowed_meetings(db, settings)
        )
    except cloud.CloudNotAllowedError:
        return "This meeting is not approved for cloud transcription"
    if not settings.sarvam_api_key:
        return "Sarvam is not configured"
    return None


def choices(db: Session, meeting: Conversation, settings: Settings) -> list[ModelChoice]:
    default = settings.asr_chain[0] if settings.asr_chain else None
    out = []
    for provider in settings.asr_selectable:
        if provider == "indic_worker":
            ok, reason, since = _indic(db, meeting, settings)
            out.append(
                ModelChoice(provider, label(provider), ok, provider == default, reason, since)
            )
        elif provider == "sarvam":
            reason = _sarvam(db, meeting, settings)
            out.append(
                ModelChoice(
                    provider,
                    label(provider),
                    reason is None,
                    provider == default,
                    reason,
                    cloud=True,
                )
            )
        else:
            out.append(ModelChoice(provider, label(provider), True, provider == default))
    return out


def choice(
    db: Session, meeting: Conversation, settings: Settings, provider: str
) -> ModelChoice | None:
    return next((c for c in choices(db, meeting, settings) if c.provider == provider), None)


def meeting_of(db: Session, conversation_id: uuid.UUID) -> Conversation | None:
    return db.get(Conversation, conversation_id)
