"""Uploading a conversation's audio tracks and handing the recording to the pipeline.

The desktop app creates the conversation, uploads each track once, then calls
`complete`, which closes the recording and queues the `transcribe` job.

A recording that was interrupted can be continued (plan 10.22): the owner calls
`continue`, which opens a new part; its audio is recorded or uploaded like the first
part's, and `complete` queues the transcription of the new part only. Nothing added:
`complete` closes the meeting again as it was.
"""

import hashlib
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import BinaryIO

from fastapi import APIRouter, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from smriti_backend.access.dependencies import (
    EditableConversation,
    OwnedConversation,
    ViewableConversation,
)
from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.api.deps import AppJobQueue, AppSettings, AppStorage, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.recordings.models import AudioTrack, TrackSource, required_sources
from smriti_backend.recordings.parts import current_audio
from smriti_backend.storage import Storage

logger = logging.getLogger(__name__)

router = APIRouter(tags=["recordings"])

TRANSCRIBE_STAGE = "transcribe"

# Accepted upload content types and the extension the stored file gets.
AUDIO_EXTENSIONS = {
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/webm": ".webm",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
}

DOWNLOAD_CHUNK_BYTES = 1024 * 1024


class TrackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    source: TrackSource
    content_type: str
    size_bytes: int
    sha256: str
    original_filename: str | None
    uploaded_by: uuid.UUID | None
    created_at: datetime
    # 0 for the first recording, 1, 2, ... for audio added later (plan 10.22).
    part: int = 0


class CompleteOut(BaseModel):
    conversation_id: uuid.UUID
    recording_completed_at: datetime
    # None: a continued recording closed with nothing added.
    job_id: uuid.UUID | None
    recording_parts: int = 1


class ContinueOut(BaseModel):
    conversation_id: uuid.UUID
    recording_parts: int
    # The part now open for recording or upload.
    part: int


def open_part(conversation: Conversation) -> int:
    """The part being recorded (or, once complete, the last one)."""
    return (conversation.recording_parts or 1) - 1


class _HashingReader:
    """Wraps a file, hashing and counting the bytes as they are read."""

    def __init__(self, raw: BinaryIO) -> None:
        self._raw = raw
        self.sha256 = hashlib.sha256()
        self.size = 0

    def read(self, n: int = -1) -> bytes:
        chunk = self._raw.read(n)
        self.sha256.update(chunk)
        self.size += len(chunk)
        return chunk


def _lock_open_recording(db: DbSession, conversation: Conversation) -> None:
    """Lock the conversation row so uploads and `complete` cannot interleave, and
    refuse changes once the recording is complete."""
    db.refresh(conversation, with_for_update=True)
    if conversation.recording_completed_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="recording is already complete")


def _find_track(
    db: DbSession, user: User, conversation_id: uuid.UUID, source: TrackSource, part: int = 0
) -> AudioTrack | None:
    stmt = select(AudioTrack).where(
        AudioTrack.conversation_id == conversation_id,
        AudioTrack.source == source,
        AudioTrack.part == part,
    )
    return db.scalars(restrict_to_accessible(stmt, user, AudioTrack.conversation_id)).first()


def _delete_quietly(storage: Storage, key: str) -> None:
    try:
        storage.delete(key)
    except OSError:
        logger.exception("could not remove unreferenced upload %s", key)


@router.post(
    "/conversations/{conversation_id}/tracks/{source}",
    response_model=TrackOut,
    status_code=201,
)
def upload_track(
    source: TrackSource,
    file: UploadFile,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    storage: AppStorage,
    settings: AppSettings,
    request: Request,
) -> TrackOut:
    """Upload one audio track. Each track can be uploaded once and never replaced."""
    _lock_open_recording(db, conversation)
    if source not in required_sources(conversation.meeting_type):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{conversation.meeting_type.value} meetings have no {source.value} track",
        )
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    extension = AUDIO_EXTENSIONS.get(content_type)
    if extension is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"unsupported audio type {content_type!r}",
        )
    if file.size is not None and file.size > settings.max_upload_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="upload too large")
    part = open_part(conversation)
    if _find_track(db, user, conversation.id, source, part) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{source.value} track already exists")

    # A fresh id per attempt, so a failed attempt's file can never block a retry.
    track_id = uuid.uuid4()
    key = f"conversations/{conversation.id}/audio/{source.value}-{track_id}{extension}"
    reader = _HashingReader(file.file)
    storage.save(key, reader)  # type: ignore[arg-type]  # only read() is used
    try:
        if reader.size == 0:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="empty upload")
        if reader.size > settings.max_upload_bytes:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="upload too large")
        track = AudioTrack(
            id=track_id,
            conversation_id=conversation.id,
            source=source,
            storage_key=key,
            content_type=content_type,
            size_bytes=reader.size,
            sha256=reader.sha256.hexdigest(),
            original_filename=file.filename,
            uploaded_by=user.id,
            capture="upload",
            part=part,
        )
        db.add(track)
        record(
            db,
            actor_id=user.id,
            action=AuditAction.CREATE,
            resource_type="audio_track",
            resource_id=track.id,
            details={
                "conversation_id": str(conversation.id),
                "source": source.value,
                "size_bytes": reader.size,
                "sha256": track.sha256,
                "part": part,
            },
            request=request,
        )
        db.commit()
    except IntegrityError:
        _delete_quietly(storage, key)
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"{source.value} track already exists"
        ) from None
    except BaseException:
        _delete_quietly(storage, key)
        raise
    return TrackOut.model_validate(track)


@router.get("/conversations/{conversation_id}/tracks", response_model=list[TrackOut])
def list_tracks(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> list[TrackOut]:
    stmt = (
        select(AudioTrack)
        .where(AudioTrack.conversation_id == conversation.id)
        .order_by(AudioTrack.part, AudioTrack.source)
    )
    tracks = db.scalars(restrict_to_accessible(stmt, user, AudioTrack.conversation_id)).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="audio_track",
        details={"conversation_id": str(conversation.id), "listed": [str(t.id) for t in tracks]},
        request=request,
    )
    db.commit()
    return [TrackOut.model_validate(t) for t in tracks]


def _stream(fileobj: BinaryIO) -> Iterator[bytes]:
    with fileobj:
        while chunk := fileobj.read(DOWNLOAD_CHUNK_BYTES):
            yield chunk


@router.get("/conversations/{conversation_id}/tracks/{source}/audio")
def download_track(
    source: TrackSource,
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    storage: AppStorage,
    request: Request,
) -> StreamingResponse:
    # The whole meeting: a recording continued later plays as one timeline (10.22).
    if _find_track(db, user, conversation.id, source) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="track not found")
    track = current_audio(db, conversation.id).get(source)
    if track is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="track not found")
    fileobj = storage.open(track.storage_key)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="audio_track",
        resource_id=track.id,
        details={
            "conversation_id": str(conversation.id),
            "source": source.value,
            "parts": track.parts,
        },
        request=request,
    )
    db.commit()
    return StreamingResponse(
        _stream(fileobj),
        media_type=track.content_type,
        headers={"Content-Length": str(track.size_bytes)},
    )


@router.post("/conversations/{conversation_id}/recording/continue", response_model=ContinueOut)
def continue_recording(
    conversation: OwnedConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> ContinueOut:
    """Open a new part of a finished recording (plan 10.22; the owner only): record
    more (web or desktop recorder) or upload more audio, then `complete`. The
    recording notice must be confirmed again before recording (rule 6)."""
    db.refresh(conversation, with_for_update=True)
    if conversation.recording_completed_at is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="the recording is still open")
    conversation.recording_parts = (conversation.recording_parts or 1) + 1
    conversation.recording_completed_at = None
    conversation.recording_consent_at = None
    conversation.recording_consent_by = None
    conversation.recording_notice_version = None
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="conversation",
        resource_id=conversation.id,
        details={"recording_continued": True, "part": open_part(conversation)},
        request=request,
    )
    db.commit()
    return ContinueOut(
        conversation_id=conversation.id,
        recording_parts=conversation.recording_parts,
        part=open_part(conversation),
    )


@router.post("/conversations/{conversation_id}/recording/complete", response_model=CompleteOut)
def complete_recording(
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> CompleteOut:
    """Close the recording to further uploads and queue it for transcription. For a
    continued recording, only the new part is transcribed; with nothing added, the
    meeting is closed again as it was (no job)."""
    _lock_open_recording(db, conversation)
    part = open_part(conversation)
    stmt = select(AudioTrack.source).where(
        AudioTrack.conversation_id == conversation.id, AudioTrack.part == part
    )
    stmt = restrict_to_accessible(stmt, user, AudioTrack.conversation_id, AccessLevel.EDITOR)
    have = set(db.scalars(stmt))
    if part > 0 and not have:
        conversation.recording_parts = part
        conversation.recording_completed_at = datetime.now(UTC)
        record(
            db,
            actor_id=user.id,
            action=AuditAction.EDIT,
            resource_type="conversation",
            resource_id=conversation.id,
            details={"recording_completed": True, "nothing_added": True},
            request=request,
        )
        db.commit()
        return CompleteOut(
            conversation_id=conversation.id,
            recording_completed_at=conversation.recording_completed_at,
            job_id=None,
            recording_parts=conversation.recording_parts,
        )
    # A later part may have one source only (the other is silence there).
    missing = required_sources(conversation.meeting_type) - have if part == 0 else set()
    if missing:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"missing tracks: {', '.join(sorted(missing))}",
        )

    conversation.recording_completed_at = datetime.now(UTC)
    # Same transaction: the job exists if and only if the recording is complete.
    job_id = queue.enqueue(TRANSCRIBE_STAGE, {"conversation_id": str(conversation.id)}, session=db)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="conversation",
        resource_id=conversation.id,
        details={"recording_completed": True, "job_id": str(job_id), "part": part},
        request=request,
    )
    db.commit()
    return CompleteOut(
        conversation_id=conversation.id,
        recording_completed_at=conversation.recording_completed_at,
        job_id=job_id,
        recording_parts=conversation.recording_parts,
    )
