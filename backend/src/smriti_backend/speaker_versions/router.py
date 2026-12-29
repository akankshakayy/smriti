"""Speaker versions on the Speakers tab (plan 10.58): what another diarizer and open-set
voice matching found, next to the meeting's current speakers. Read-only; audited."""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.api.deps import AppJobQueue, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import User
from smriti_backend.speaker_versions import service
from smriti_backend.speaker_versions.models import SpeakerVersion

router = APIRouter(tags=["speaker-versions"])


class VoiceOut(BaseModel):
    label: str
    seconds: float
    clean_seconds: float
    sureness: str  # sure | likely | could_be_a_or_b | unknown
    reason: str | None
    name: str | None  # the suggested person (only when named)
    best_name: str | None  # for "could be A or B": A
    second_name: str | None  # ... and B
    best_score: float | None
    second_score: float | None
    threshold: float | None
    clips: list[dict[str, Any]]


class VersionOut(BaseModel):
    id: uuid.UUID
    model: str
    status: str
    target_speakers: int | None
    created_at: datetime
    finished_at: datetime | None
    error: str | None
    # 10.71: when the separation started and about when it should be done (from the
    # speed of earlier versions); None while waiting or once finished.
    started_at: datetime | None
    expected_at: datetime | None
    summary: dict[str, Any]
    voices: list[VoiceOut]


def _names(db: DbSession, ids: set[str]) -> dict[str, str]:
    if not ids:
        return {}
    rows = db.scalars(select(User).where(User.id.in_([uuid.UUID(i) for i in ids]))).all()
    return {str(u.id): u.display_name or u.username for u in rows}


def _out(db: DbSession, v: SpeakerVersion) -> VersionOut:
    ids = {x for s in v.speakers for x in (s.get("best_user"), s.get("second_user")) if x}
    names = _names(db, ids)
    voices = []
    for s in v.speakers:
        ambiguous = s.get("sureness") == "could_be_a_or_b"
        voices.append(
            VoiceOut(
                label=s["label"],
                seconds=s.get("seconds", 0.0),
                clean_seconds=s.get("clean_seconds", 0.0),
                sureness=s.get("sureness", "unknown"),
                reason=s.get("reason"),
                name=names.get(s.get("user_id") or ""),
                best_name=names.get(s.get("best_user") or "") if ambiguous else None,
                second_name=names.get(s.get("second_user") or "") if ambiguous else None,
                best_score=s.get("best_score"),
                second_score=s.get("second_score"),
                threshold=s.get("threshold"),
                clips=s.get("clips", []),
            )
        )
    started, expected = service.timing(db, v)
    return VersionOut(
        id=v.id,
        model=v.model,
        status=v.status,
        target_speakers=v.target_speakers,
        created_at=v.created_at,
        finished_at=v.finished_at,
        error=v.error,
        started_at=started,
        expected_at=expected,
        summary=v.summary or {},
        voices=voices,
    )


@router.get("/conversations/{conversation_id}/speaker-versions", response_model=list[VersionOut])
def list_versions(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[VersionOut]:
    rows = db.scalars(
        select(SpeakerVersion)
        .where(SpeakerVersion.conversation_id == conversation.id)
        .order_by(SpeakerVersion.created_at.desc())
        .limit(5)
    ).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="speaker_versions",
        resource_id=conversation.id,
        details={"versions": len(rows)},
        request=request,
    )
    db.commit()
    return [_out(db, v) for v in rows]


@router.post("/conversations/{conversation_id}/speaker-versions", response_model=VersionOut)
def request_version(
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> VersionOut:
    """Make a new speaker version with pyannote community-1 on the R730 host."""
    version, _ = service.request(db, queue, conversation, actor_id=user.id)
    if version is None:
        from fastapi import HTTPException, status

        raise HTTPException(status.HTTP_409_CONFLICT, detail="not possible for this recording")
    db.commit()
    return _out(db, version)
