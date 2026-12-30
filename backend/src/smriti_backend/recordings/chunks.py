"""Resumable, chunked track upload, while recording (plan 12.8; the desktop app's
upload queue, 12.6, will use the same API), and the recording notice consent.

    POST /conversations/{id}/recording/consent           participants were informed
    PUT  /conversations/{id}/tracks/{source}/chunks/{n}  one chunk (raw body,
                                                          X-Chunk-SHA256 header)
    GET  /conversations/{id}/tracks/{source}/chunks      what the server has (resume)
    POST /conversations/{id}/tracks/{source}/chunks/finalize   join into the track

Each chunk is checked against its SHA-256 and stored as soon as it arrives, so a
crash or a closed tab loses at most the chunk in flight. Re-sending a chunk the
server already has is harmless (same checksum: 200; a different body for that
index: 409). No chunk is accepted before the recorder confirms that participants
were told about the recording (rule 6; 428). Finalize joins chunks 0..n-1 in order
into one immutable track (the same `audio_tracks` row a file upload makes, with
the whole file's checksum), then deletes the chunks. POST
/conversations/{id}/recording/complete then starts the pipeline as usual.
"""

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Annotated, BinaryIO, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from smriti_backend.access.dependencies import EditableConversation, ViewableConversation
from smriti_backend.api.deps import AppJobQueue, AppSettings, AppStorage, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.models import Conversation, TrackSource
from smriti_backend.recordings.models import AudioTrack, TrackChunk, required_sources
from smriti_backend.recordings.router import (
    AUDIO_EXTENSIONS,
    TrackOut,
    _delete_quietly,
    _lock_open_recording,
    open_part,
)
from smriti_backend.remote_asr.live import start_live
from smriti_backend.storage import Storage

router = APIRouter(tags=["recordings"])

MAX_CHUNK_BYTES = 64 * 1024 * 1024
MAX_CHUNKS = 100_000


class ConsentIn(BaseModel):
    # The recorder confirms everyone present was told the meeting is recorded.
    participants_informed: bool
    notice_version: str = Field(min_length=1, max_length=50)


class ConsentOut(BaseModel):
    recording_consent_at: datetime
    recording_consent_by: uuid.UUID
    recording_notice_version: str


class ChunkOut(BaseModel):
    index: int
    size_bytes: int
    sha256: str


class ChunkPutOut(ChunkOut):
    # stored | already_received
    status: str


class ChunksOut(BaseModel):
    chunks: list[ChunkOut]
    total_bytes: int
    # The lowest index not received yet (where an uploader resumes).
    next_index: int
    # A track already exists for this source: nothing more to upload.
    finalized: bool
    # When the last chunk arrived: an interrupted recording stopped about then.
    last_received_at: datetime | None = None


class FinalizeIn(BaseModel):
    chunk_count: int = Field(ge=1, le=MAX_CHUNKS)
    content_type: str = Field(default="audio/webm", max_length=100)
    filename: str | None = Field(default=None, max_length=255)
    # Who recorded it: the web app's recorder or the desktop recorder (metrics only).
    client: Literal["web", "recorder"] = "web"


def _check_source(conversation: Conversation, source: TrackSource) -> None:
    if source not in required_sources(conversation.meeting_type):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{conversation.meeting_type.value} meetings have no {source.value} track",
        )


def _track_exists(db: DbSession, conversation: Conversation, source: TrackSource) -> bool:
    """The open (or last) recording part already has this source's track."""
    return (
        db.scalars(
            select(AudioTrack.id).where(
                AudioTrack.conversation_id == conversation.id,
                AudioTrack.source == source,
                AudioTrack.part == open_part(conversation),
            )
        ).first()
        is not None
    )


def _chunks(db: DbSession, conversation: Conversation, source: TrackSource) -> list[TrackChunk]:
    return list(
        db.scalars(
            select(TrackChunk)
            .where(
                TrackChunk.conversation_id == conversation.id,
                TrackChunk.source == source,
                TrackChunk.part == open_part(conversation),
            )
            .order_by(TrackChunk.index)
        )
    )


@router.post("/conversations/{conversation_id}/recording/consent", response_model=ConsentOut)
def confirm_consent(
    body: ConsentIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> ConsentOut:
    """Record that participants were told about the recording, before it starts."""
    if not body.participants_informed:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="participants must be informed before recording",
        )
    _lock_open_recording(db, conversation)
    if conversation.recording_consent_at is None:
        conversation.recording_consent_at = datetime.now(UTC)
        conversation.recording_consent_by = user.id
        conversation.recording_notice_version = body.notice_version
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="recording_consent",
        resource_id=conversation.id,
        details={"notice_version": body.notice_version, "participants_informed": True},
        request=request,
    )
    db.commit()
    return ConsentOut(
        recording_consent_at=conversation.recording_consent_at,  # type: ignore[arg-type]
        recording_consent_by=conversation.recording_consent_by,  # type: ignore[arg-type]
        recording_notice_version=conversation.recording_notice_version,  # type: ignore[arg-type]
    )


async def chunk_body(request: Request) -> bytes:
    """The whole chunk, read before the meeting's row is locked: waiting for a slow upload
    while holding that lock let a second upload of the same meeting stop the server."""
    return await request.body()


@router.put(
    "/conversations/{conversation_id}/tracks/{source}/chunks/{index}",
    response_model=ChunkPutOut,
)
def put_chunk(
    source: TrackSource,
    index: int,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    storage: AppStorage,
    settings: AppSettings,
    queue: AppJobQueue,
    request: Request,
    x_chunk_sha256: Annotated[str, Header(min_length=64, max_length=64)],
    data: Annotated[bytes, Depends(chunk_body)],
) -> ChunkPutOut:
    """Store one chunk. 422 if it does not match its checksum; 409 if this index
    already holds a different chunk; 428 before the recording notice is confirmed."""
    _check_source(conversation, source)
    if not 0 <= index < MAX_CHUNKS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="chunk index out of range"
        )
    if conversation.recording_consent_at is None:
        raise HTTPException(
            status.HTTP_428_PRECONDITION_REQUIRED,
            detail="confirm that participants were informed before recording",
        )
    _lock_open_recording(db, conversation)
    if _track_exists(db, conversation, source):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{source.value} track already exists")
    content_type = (request.headers.get("content-type") or "audio/webm").split(";")[0].strip()
    if content_type.lower() not in AUDIO_EXTENSIONS:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"unsupported audio type {content_type!r}",
        )
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="empty chunk")
    if len(data) > MAX_CHUNK_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="chunk too large")
    digest = hashlib.sha256(data).hexdigest()
    if digest != x_chunk_sha256.lower():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="chunk does not match its checksum"
        )
    existing = db.scalars(
        select(TrackChunk).where(
            TrackChunk.conversation_id == conversation.id,
            TrackChunk.source == source,
            TrackChunk.part == open_part(conversation),
            TrackChunk.index == index,
        )
    ).first()
    if existing is not None:
        if existing.sha256 != digest:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=f"chunk {index} was already received with other data",
            )
        return ChunkPutOut(index=index, size_bytes=existing.size_bytes, sha256=digest,
                           status="already_received")  # fmt: skip
    received = sum(c.size_bytes for c in _chunks(db, conversation, source))
    if received + len(data) > settings.max_upload_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="recording too large")
    part = open_part(conversation)
    folder = f"conversations/{conversation.id}/audio/chunks/{source.value}"
    if part:
        folder += f"/part-{part}"
    key = f"{folder}/{index:06d}-{uuid.uuid4()}.part"
    storage.save(key, data)
    try:
        db.add(
            TrackChunk(
                conversation_id=conversation.id, source=source, part=part, index=index,
                storage_key=key,
                content_type=content_type.lower(), size_bytes=len(data), sha256=digest,
                uploaded_by=user.id,
            )
        )  # fmt: skip
        # The recording is going on: the Indic worker may transcribe it live (10.23),
        # from its first chunk on, also when live transcription was switched on (or the
        # worker came back) in the middle of a meeting; once per recording part.
        start_live(db, queue, conversation, part, settings)
        db.commit()
    except IntegrityError:
        db.rollback()
        _delete_quietly(storage, key)
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"chunk {index} was just received"
        ) from None
    return ChunkPutOut(index=index, size_bytes=len(data), sha256=digest, status="stored")


@router.get("/conversations/{conversation_id}/tracks/{source}/chunks", response_model=ChunksOut)
def list_chunks(
    source: TrackSource,
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> ChunksOut:
    """What the server has received so far, to resume an interrupted upload."""
    chunks = _chunks(db, conversation, source)
    have = {c.index for c in chunks}
    next_index = next(i for i in range(len(have) + 1) if i not in have)
    record(db, actor_id=user.id, action=AuditAction.READ, resource_type="track_chunks",
           resource_id=conversation.id, details={"source": source.value, "count": len(chunks)},
           request=request)  # fmt: skip
    db.commit()
    return ChunksOut(
        chunks=[ChunkOut(index=c.index, size_bytes=c.size_bytes, sha256=c.sha256) for c in chunks],
        total_bytes=sum(c.size_bytes for c in chunks),
        next_index=next_index,
        finalized=_track_exists(db, conversation, source),
        last_received_at=max((c.created_at for c in chunks), default=None),
    )


class _JoinedReader:
    """The chunks' files read one after the other, hashed on the way."""

    def __init__(self, storage: Storage, keys: list[str]) -> None:
        self._storage, self._keys = storage, list(keys)
        self._current: BinaryIO | None = None
        self.sha256 = hashlib.sha256()
        self.size = 0

    def read(self, n: int = -1) -> bytes:
        out = bytearray()
        while n < 0 or len(out) < n:
            if self._current is None:
                if not self._keys:
                    break
                self._current = self._storage.open(self._keys.pop(0))
            piece = self._current.read(-1 if n < 0 else n - len(out))
            if not piece:
                self._current.close()
                self._current = None
                continue
            out += piece
        data = bytes(out)
        self.sha256.update(data)
        self.size += len(data)
        return data


@router.post(
    "/conversations/{conversation_id}/tracks/{source}/chunks/finalize",
    response_model=TrackOut,
    status_code=201,
)
def finalize_chunks(
    source: TrackSource,
    body: FinalizeIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    storage: AppStorage,
    request: Request,
) -> TrackOut:
    """Join chunks 0..chunk_count-1 into the track (immutable, like a file upload).
    409 if any chunk is missing (the response lists them) or the track exists."""
    _check_source(conversation, source)
    _lock_open_recording(db, conversation)
    if _track_exists(db, conversation, source):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{source.value} track already exists")
    chunks = _chunks(db, conversation, source)
    have = {c.index for c in chunks}
    missing = [i for i in range(body.chunk_count) if i not in have]
    extra = sorted(i for i in have if i >= body.chunk_count)
    if missing or extra:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"chunks do not match: missing {missing[:20]}, unexpected {extra[:20]}",
        )
    content_type = body.content_type.split(";")[0].strip().lower()
    extension = AUDIO_EXTENSIONS.get(content_type)
    if extension is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"unsupported audio type {content_type!r}",
        )
    track_id = uuid.uuid4()
    key = f"conversations/{conversation.id}/audio/{source.value}-{track_id}{extension}"
    reader = _JoinedReader(storage, [c.storage_key for c in chunks])
    storage.save(key, reader)  # type: ignore[arg-type]  # only read() is used
    try:
        track = AudioTrack(
            id=track_id, conversation_id=conversation.id, source=source, storage_key=key,
            content_type=content_type, size_bytes=reader.size, sha256=reader.sha256.hexdigest(),
            original_filename=body.filename or f"recording-{source.value}{extension}",
            uploaded_by=user.id, capture=body.client, part=open_part(conversation),
        )  # fmt: skip
        db.add(track)
        keys = [c.storage_key for c in chunks]
        for c in chunks:
            db.delete(c)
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
                "chunks": body.chunk_count,
                "via": "chunked upload",
                "part": track.part,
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
    for k in keys:
        _delete_quietly(storage, k)
    return TrackOut.model_validate(track)
