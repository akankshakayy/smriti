"""Labelling mode (plans 10.54-10.57): the meeting's answer key, edited by its owner
and editors (an admin labels a meeting only when its owner shares it with them as an
editor: admins get no meeting content by role). Every read and write is audited
(counts only, never text)."""

import uuid
from array import array
from datetime import datetime
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.access.dependencies import EditableConversation
from smriti_backend.answer_key import runs, service
from smriti_backend.answer_key.audio import MAX_CLIP_MS, decode_range, peaks, wav_bytes
from smriti_backend.answer_key.models import AnswerKeyScore, AnswerKeyVersion
from smriti_backend.api.deps import AppJobQueue, AppStorage, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import TrackSource
from smriti_backend.recordings.parts import AudioRef, current_audio

router = APIRouter(tags=["answer-key"])

MAX_FILE_BYTES = 2_000_000


class PersonOut(BaseModel):
    user_id: uuid.UUID
    name: str
    enrolled: bool
    in_meeting: bool


class KeyOut(BaseModel):
    conversation_id: uuid.UUID
    number: int | None
    source: str | None
    created_by: str | None
    created_at: datetime | None
    draft: bool
    lines: list[dict[str, Any]]
    labelled: list[list[int]]
    people: list[PersonOut]
    sources: list[str]
    duration_ms: int


class SavedOut(BaseModel):
    number: int
    created_at: datetime | None


class VersionOut(BaseModel):
    number: int
    source: str
    created_by: str | None
    created_at: datetime
    lines: int
    labelled_seconds: float


class ScoreOut(BaseModel):
    key_number: int
    kind: str
    result: dict[str, Any]
    created_at: datetime


class QueuedOut(BaseModel):
    queued: list[str]


def _audit(
    db: DbSession,
    user: User,
    cid: uuid.UUID,
    action: AuditAction,
    request: Request,
    **details: Any,  # noqa: ANN401
) -> None:
    record(
        db,
        actor_id=user.id,
        action=action,
        resource_type="answer_key",
        resource_id=cid,
        details=details,
        request=request,
    )


def _name(db: DbSession, user_id: uuid.UUID | None) -> str | None:
    if user_id is None:
        return None
    u = db.get(User, user_id)
    return (u.display_name or u.username) if u else None


@router.get("/conversations/{conversation_id}/answer-key", response_model=KeyOut)
def get_key(
    conversation: EditableConversation, user: CurrentUser, db: DbSession, request: Request
) -> KeyOut:
    key = service.latest(db, conversation.id)
    lines = key.lines if key is not None else service.draft(db, conversation)
    duration = max((int(x["end_ms"]) for x in lines), default=0)
    sources = sorted(s.value for s in current_audio(db, conversation.id))
    out = KeyOut(
        conversation_id=conversation.id,
        number=key.number if key else None,
        source=key.source if key else None,
        created_by=_name(db, key.created_by) if key else None,
        created_at=key.created_at if key else None,
        draft=key is None,
        lines=lines,
        labelled=key.labelled if key else [],
        people=[PersonOut(**p.__dict__) for p in service.people(db, conversation)],
        sources=sources,
        duration_ms=duration,
    )
    _audit(
        db, user, conversation.id, AuditAction.READ, request, number=out.number, lines=len(lines)
    )
    db.commit()
    return out


@router.put("/conversations/{conversation_id}/answer-key", response_model=SavedOut)
def save_key(
    body: service.KeyIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> SavedOut:
    try:
        version = service.save(db, conversation, body, user)
    except service.StaleBase as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"someone saved version {exc.newest} meanwhile: reload to continue",
        ) from exc
    except service.KeyError_ as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    _audit(
        db,
        user,
        conversation.id,
        AuditAction.EDIT,
        request,
        number=version.number,
        **service.counts(version.lines, version.labelled),
    )
    db.commit()
    return SavedOut(number=version.number, created_at=version.created_at)


@router.post("/conversations/{conversation_id}/answer-key/import", response_model=SavedOut)
async def import_key(
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
    file: Annotated[UploadFile, File()],
    source: Annotated[TrackSource, Form()] = TrackSource.MIC,
) -> SavedOut:
    data = await file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="file too large")
    try:
        key = service.parse_file(db, conversation, data, source)
        version = service.save(db, conversation, key, user, source="file")
    except (service.KeyError_, ValueError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)[:200]) from exc
    _audit(
        db,
        user,
        conversation.id,
        AuditAction.CREATE,
        request,
        number=version.number,
        imported=True,
        **service.counts(version.lines, version.labelled),
    )
    db.commit()
    return SavedOut(number=version.number, created_at=version.created_at)


@router.get("/conversations/{conversation_id}/answer-key/versions", response_model=list[VersionOut])
def versions(
    conversation: EditableConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[VersionOut]:
    rows = db.scalars(
        select(AnswerKeyVersion)
        .where(AnswerKeyVersion.conversation_id == conversation.id)
        .order_by(AnswerKeyVersion.number.desc())
    ).all()
    out = [
        VersionOut(
            number=v.number,
            source=v.source,
            created_by=_name(db, v.created_by),
            created_at=v.created_at,
            lines=len(v.lines),
            labelled_seconds=round(sum(e - s for s, e in v.labelled) / 1000, 1),
        )
        for v in rows
    ]
    _audit(db, user, conversation.id, AuditAction.READ, request, versions=len(out))
    db.commit()
    return out


def _stretch(
    db: DbSession,
    storage: AppStorage,
    cid: uuid.UUID,
    source: TrackSource,
    start_ms: int,
    end_ms: int,
) -> tuple[array, AudioRef]:
    if end_ms <= start_ms or end_ms - start_ms > MAX_CLIP_MS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="stretch too long")
    track = current_audio(db, cid).get(source)
    if track is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="track not found")
    with storage.open(track.storage_key) as f:
        return decode_range(f, start_ms, end_ms), track


@router.get("/conversations/{conversation_id}/answer-key/audio")
def clip(
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    storage: AppStorage,
    request: Request,
    source: TrackSource,
    start_ms: Annotated[int, Query(ge=0)],
    end_ms: Annotated[int, Query(gt=0)],
) -> Response:
    samples, track = _stretch(db, storage, conversation.id, source, start_ms, end_ms)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="audio_track",
        resource_id=track.id,
        request=request,
        details={
            "conversation_id": str(conversation.id),
            "source": source.value,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "clip": True,
        },
    )
    db.commit()
    return Response(
        wav_bytes(samples),
        media_type="audio/wav",
        headers={"Cache-Control": "private, max-age=600"},
    )


class PeaksOut(BaseModel):
    start_ms: int
    end_ms: int
    peaks: list[float]


@router.get("/conversations/{conversation_id}/answer-key/peaks", response_model=PeaksOut)
def waveform(
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    storage: AppStorage,
    request: Request,
    source: TrackSource,
    start_ms: Annotated[int, Query(ge=0)],
    end_ms: Annotated[int, Query(gt=0)],
    bins: Annotated[int, Query(ge=10, le=2000)] = 400,
) -> PeaksOut:
    samples, track = _stretch(db, storage, conversation.id, source, start_ms, end_ms)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="audio_track",
        resource_id=track.id,
        request=request,
        details={
            "conversation_id": str(conversation.id),
            "source": source.value,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "peaks": True,
        },
    )
    db.commit()
    return PeaksOut(start_ms=start_ms, end_ms=end_ms, peaks=peaks(samples, bins))


def _queue_once(
    db: DbSession, queue: AppJobQueue, cid: uuid.UUID, stage: str, payload: dict[str, Any]
) -> bool:
    """One run at a time per meeting, scoring or learning (10.71). The key's row is
    locked, so two clicks at once cannot both queue."""
    db.scalar(
        select(AnswerKeyVersion.id)
        .where(AnswerKeyVersion.conversation_id == cid)
        .order_by(AnswerKeyVersion.number.desc())
        .limit(1)
        .with_for_update()
    )
    if runs.busy(db, cid):
        return False
    queue.enqueue(stage, payload, session=db)
    return True


def _labelled_key(db: DbSession, cid: uuid.UUID) -> AnswerKeyVersion:
    key = service.latest(db, cid)
    if key is None or not key.labelled:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="mark a stretch as fully labelled first"
        )
    return key


@router.post("/conversations/{conversation_id}/answer-key/score", response_model=QueuedOut)
def score(
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> QueuedOut:
    """Speaker separation and voice matching on the labelled stretches (numbers only)."""
    key = _labelled_key(db, conversation.id)
    payload = {
        "conversation_id": str(conversation.id),
        "key_number": key.number,
        "requested_by": str(user.id),
    }
    queued = [runs.SCORE] if _queue_once(db, queue, conversation.id, runs.SCORE, payload) else []
    _audit(
        db, user, conversation.id, AuditAction.CREATE, request, number=key.number, scoring=queued
    )
    db.commit()
    return QueuedOut(queued=queued)


@router.post("/conversations/{conversation_id}/answer-key/learn", response_model=QueuedOut)
def learn(
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> QueuedOut:
    """Teach enrolled people's voiceprints from the labelled stretches, kept only if
    held-out wrong names do not rise (guests never get a voiceprint)."""
    key = _labelled_key(db, conversation.id)
    payload = {
        "conversation_id": str(conversation.id),
        "key_number": key.number,
        "requested_by": str(user.id),
    }
    queued = [runs.LEARN] if _queue_once(db, queue, conversation.id, runs.LEARN, payload) else []
    _audit(
        db,
        user,
        conversation.id,
        AuditAction.CREATE,
        request,
        number=key.number,
        learning=bool(queued),
    )
    db.commit()
    return QueuedOut(queued=queued)


@router.get("/conversations/{conversation_id}/answer-key/scores", response_model=list[ScoreOut])
def scores(
    conversation: EditableConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[ScoreOut]:
    rows = db.scalars(
        select(AnswerKeyScore)
        .where(AnswerKeyScore.conversation_id == conversation.id)
        .order_by(AnswerKeyScore.created_at.desc())
        .limit(30)
    ).all()
    _audit(db, user, conversation.id, AuditAction.READ, request, scores=len(rows))
    db.commit()
    return [
        ScoreOut(key_number=r.key_number, kind=r.kind, result=r.result, created_at=r.created_at)
        for r in rows
    ]


@router.get("/conversations/{conversation_id}/answer-key/runs", response_model=list[runs.RunOut])
def key_runs(
    conversation: EditableConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[runs.RunOut]:
    """The latest Score now and Learn voices runs with their state (10.71)."""
    out = runs.recent(db, conversation.id)
    _audit(db, user, conversation.id, AuditAction.READ, request, runs=len(out))
    db.commit()
    return out
