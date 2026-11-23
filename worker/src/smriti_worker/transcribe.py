"""The `transcribe` stage: speech recognition for every audio track of a conversation.

Writes one raw ASR transcript version (CLAUDE.md rule 2): the model's full output
as JSON in Storage, plus its segments in the database. Both are written once and
never modified. Mic and system tracks are transcribed separately; each segment
records its track, but no speaker identity is invented (rule 3).

To re-transcribe (e.g. after an ASR fix), a job names the raw version it
`replaces`: a new raw version is written next to it, never over it, and the
later stages follow the newest one. `python -m smriti_worker retranscribe <id>`.
"""

import json
import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend import cloud
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.confidence import words_rows
from smriti_backend.conversations.models import (
    Conversation,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import JobQueue
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.settings import Settings, get_settings
from smriti_backend.storage import Storage
from smriti_worker.asr import AsrResult, Transcriber, provider_of

logger = logging.getLogger(__name__)


class TranscriptionInputError(Exception):
    """The conversation cannot be transcribed as it stands; retrying will not help."""


@dataclass(frozen=True)
class _Track:
    id: uuid.UUID
    source: TrackSource
    storage_key: str
    sha256: str


def latest_raw_transcript_id(session: Session, conversation_id: uuid.UUID) -> uuid.UUID | None:
    """The newest raw ASR version of the conversation, if any."""
    stmt = (
        select(Transcript.id)
        .where(
            Transcript.conversation_id == conversation_id,
            Transcript.kind == TranscriptKind.RAW_ASR,
        )
        .order_by(Transcript.created_at.desc(), Transcript.id)
    )
    return session.scalars(stmt).first()


def _already_done(session: Session, conversation_id: uuid.UUID, replaces: uuid.UUID | None) -> bool:
    """A first transcription is done once any raw version exists; a
    re-transcription once the version it replaces is no longer the newest."""
    latest = latest_raw_transcript_id(session, conversation_id)
    if replaces is None:
        return latest is not None
    return latest != replaces


def _load_tracks(
    sessions: sessionmaker[Session], conversation_id: uuid.UUID, replaces: uuid.UUID | None
) -> list[_Track] | None:
    """The tracks to transcribe, or None if the job's version already exists."""
    with sessions() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise TranscriptionInputError(f"conversation {conversation_id} not found")
        if conversation.recording_completed_at is None:
            raise TranscriptionInputError(f"recording of {conversation_id} is not complete")
        if replaces is not None:
            old = session.get(Transcript, replaces)
            if (
                old is None
                or old.conversation_id != conversation_id
                or (old.kind != TranscriptKind.RAW_ASR)
            ):
                raise TranscriptionInputError(
                    f"{replaces} is not a raw transcript of conversation {conversation_id}"
                )
        if _already_done(session, conversation_id, replaces):
            return None
        tracks = session.scalars(
            select(AudioTrack)
            .where(AudioTrack.conversation_id == conversation_id)
            .order_by(AudioTrack.source)
        ).all()
        if not tracks:
            raise TranscriptionInputError(f"conversation {conversation_id} has no audio tracks")
        return [_Track(t.id, t.source, t.storage_key, t.sha256) for t in tracks]


def transcribe_conversation(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    transcriber: Transcriber,
    queue: JobQueue,
    replaces: uuid.UUID | None = None,
    settings: Settings | None = None,
) -> uuid.UUID | None:
    """Create a raw ASR transcript version and enqueue the `diarize` stage in the
    same transaction. With `replaces`, a new version next to that one. Returns its
    id, or None if it already existed (a retried job is a no-op)."""
    tracks = _load_tracks(sessions, conversation_id, replaces)
    if tracks is None:
        logger.info("conversation %s: raw transcript already done", conversation_id)
        return None

    provider = provider_of(transcriber)
    is_cloud = bool(getattr(transcriber, "is_cloud", False))
    if is_cloud:
        # Rule 1: a cloud recognizer only in development, only for approved
        # recordings. Checked before any audio leaves; refusals are audited.
        try:
            cloud.check_allowed(
                settings or get_settings(), {conversation_id}, what=f"ASR_PROVIDER={provider}"
            )
        except cloud.CloudNotAllowedError as exc:
            cloud.audit_refusal(
                sessions,
                provider=provider,
                purpose="transcribe",
                conversation_ids={conversation_id},
                reason=str(exc),
            )
            raise

    # No database transaction is held during recognition, which can take longer
    # than the meeting itself on a CPU.
    results: list[tuple[_Track, AsrResult]] = []
    for track in tracks:
        logger.info("transcribing %s track of %s", track.source.value, conversation_id)
        with storage.open(track.storage_key) as audio:
            results.append((track, transcriber.transcribe(audio)))

    transcript_id = uuid.uuid4()
    raw_key = f"conversations/{conversation_id}/transcripts/{transcript_id}/raw_asr.json"
    raw = {
        "transcript_id": str(transcript_id),
        "conversation_id": str(conversation_id),
        "model": transcriber.model_name,
        "provider": provider,
        "replaces": str(replaces) if replaces else None,
        "tracks": [
            {
                "track_id": str(track.id),
                "source": track.source.value,
                "audio_sha256": track.sha256,
                **result.to_dict(),
            }
            for track, result in results
        ],
    }
    storage.save(raw_key, json.dumps(raw, ensure_ascii=False).encode())

    try:
        with sessions.begin() as session:
            if _already_done(session, conversation_id, replaces):
                # Lost a race with another run; keep the first one.
                storage.delete(raw_key)
                return None
            session.add(
                Transcript(
                    id=transcript_id,
                    conversation_id=conversation_id,
                    kind=TranscriptKind.RAW_ASR,
                    provider=provider,
                    model=transcriber.model_name,
                    raw_output_key=raw_key,
                )
            )
            session.flush()
            pairs = [
                (
                    TranscriptSegment(
                        id=uuid.uuid4(),
                        conversation_id=conversation_id,
                        transcript_id=transcript_id,
                        source=track.source,
                        language=segment.language,
                        start_ms=segment.start_ms,
                        end_ms=segment.end_ms,
                        text=segment.text,
                    ),
                    segment,
                )
                for track, result in results
                for segment in result.segments
            ]
            segments = [row for row, _ in pairs]
            session.add_all(segments)
            session.flush()
            # Per-word confidence, derived from the same output (plans 4.6, 14.1).
            session.add_all(
                words_rows(row.id, transcript_id, asr.words) for row, asr in pairs if asr.words
            )
            queue.enqueue("diarize", {"conversation_id": str(conversation_id)}, session=session)
            record(
                session,
                actor_id=None,  # the pipeline, not a user
                action=AuditAction.CREATE,
                resource_type="transcript",
                resource_id=transcript_id,
                details={
                    "conversation_id": str(conversation_id),
                    "kind": TranscriptKind.RAW_ASR.value,
                    "model": transcriber.model_name,
                    "provider": provider,
                    "segment_count": len(segments),
                    "replaces": str(replaces) if replaces else None,
                },
            )
            if is_cloud:
                # The audio went to a cloud provider: an export (rule 5).
                record(
                    session,
                    actor_id=None,
                    action=AuditAction.EXPORT,
                    resource_type="cloud_provider",
                    resource_id=transcript_id,
                    details={
                        "provider": provider,
                        "purpose": "transcribe",
                        "meeting_ids": [str(conversation_id)],
                        "tracks": [str(track.id) for track, _ in results],
                    },
                )
    except BaseException:
        if storage.exists(raw_key):
            storage.delete(raw_key)
        raise
    logger.info(
        "conversation %s: raw transcript %s with %d segments",
        conversation_id,
        transcript_id,
        len(segments),
    )
    return transcript_id
