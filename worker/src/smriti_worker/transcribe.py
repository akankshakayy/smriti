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
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend import cloud
from smriti_backend.asr_usage import record_usage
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
from smriti_backend.metrics.collect import run_metrics
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.settings import Settings, get_settings
from smriti_backend.storage import Storage
from smriti_worker.asr import AsrResult, ProviderUnavailable, Transcriber, provider_of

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


def load_tracks(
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
    fallbacks: Sequence[Transcriber] = (),
    prior_attempts: Sequence[dict[str, str]] = (),
) -> uuid.UUID | None:
    """Create a raw ASR transcript version and enqueue the `diarize` stage in the
    same transaction. With `replaces`, a new version next to that one. Returns its
    id, or None if it already existed (a retried job is a no-op)."""
    tracks = load_tracks(sessions, conversation_id, replaces)
    if tracks is None:
        logger.info("conversation %s: raw transcript already done", conversation_id)
        return None

    settings = settings or get_settings()
    chain = [transcriber, *fallbacks]
    # Providers skipped before this stage ran (e.g. indic_worker while it was down).
    attempts: list[dict[str, str]] = [dict(a) for a in prior_attempts]
    results: list[tuple[_Track, AsrResult]] = []
    track_ms: list[int] = []
    used: Transcriber | None = None
    began = time.monotonic()
    recognition_ms = 0
    for position, candidate in enumerate(chain):
        last = position == len(chain) - 1
        name = provider_of(candidate)
        if getattr(candidate, "is_cloud", False):
            # Rule 1: a cloud recognizer only in development, only for approved
            # recordings. Checked before any audio leaves; refusals are audited. An
            # on-prem provider later in the chain may still transcribe the meeting.
            try:
                with sessions() as db:
                    allowed = cloud.allowed_meetings(db, settings)
                cloud.check_allowed(
                    settings, {conversation_id}, what=f"ASR_PROVIDER={name}", allowed=allowed
                )
            except cloud.CloudNotAllowedError as exc:
                cloud.audit_refusal(
                    sessions,
                    provider=name,
                    purpose="transcribe",
                    conversation_ids={conversation_id},
                    reason=str(exc),
                )
                if last:
                    raise
                attempts.append(
                    {"provider": name, "outcome": "skipped", "reason": "not_allowed_for_cloud"}
                )
                continue
        # No database transaction is held during recognition, which can take longer
        # than the meeting itself on a CPU.
        try:
            results = []
            track_ms = []
            for track in tracks:
                logger.info(
                    "transcribing %s track of %s with %s", track.source.value, conversation_id, name
                )
                started = time.monotonic()
                with storage.open(track.storage_key) as audio:
                    results.append((track, candidate.transcribe(audio)))
                track_ms.append(round((time.monotonic() - started) * 1000))
        except ProviderUnavailable as exc:
            attempts.append(
                {
                    "provider": name,
                    "outcome": "unavailable",
                    "reason": exc.reason,
                    "error": str(exc)[:500],
                }
            )
            logger.warning(
                "conversation %s: %s unavailable (%s): %s", conversation_id, name, exc.reason, exc
            )
            if last:
                raise
            continue
        used = candidate
        recognition_ms = sum(track_ms)
        break
    assert used is not None  # every path without a result raised
    provider = provider_of(used)
    attempts.append({"provider": provider, "outcome": "used"})
    return write_raw_version(
        sessions,
        storage,
        queue,
        settings,
        conversation_id,
        replaces,
        results,
        track_ms,
        provider=provider,
        model=used.model_name,
        attempts=attempts,
        recognition_ms=recognition_ms,
        began=began,
        is_cloud=bool(getattr(used, "is_cloud", False)),
    )


def write_raw_version(
    sessions: sessionmaker[Session],
    storage: Storage,
    queue: JobQueue,
    settings: Settings,
    conversation_id: uuid.UUID,
    replaces: uuid.UUID | None,
    results: Sequence[tuple["_Track", AsrResult]],
    track_ms: Sequence[int],
    *,
    provider: str,
    model: str,
    attempts: list[dict[str, str]],
    recognition_ms: int,
    began: float,
    is_cloud: bool,
    provider_output: dict[str, Any] | None = None,
    run_extra: dict[str, Any] | None = None,
) -> uuid.UUID | None:
    """Write the raw version (Storage + rows), its metrics and the audit entries, and
    queue `diarize`, in one transaction. Also used for the Indic worker's result
    (`provider_output`: its turns and speaker scores; `run_extra`: peak memory,
    threads). None if the version already exists."""
    # Why the first provider did not make it (None: it did).
    fallback_reason = next((a["reason"] for a in attempts if a["outcome"] != "used"), None)
    billed = sum(r.billed_seconds or 0.0 for _, r in results)

    transcript_id = uuid.uuid4()
    raw_key = f"conversations/{conversation_id}/transcripts/{transcript_id}/raw_asr.json"
    raw = {
        "transcript_id": str(transcript_id),
        "conversation_id": str(conversation_id),
        "model": model,
        "provider": provider,
        # Every provider tried, in order, and why it was skipped or not used (4.11).
        "attempts": attempts,
        "fallback_reason": fallback_reason,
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
        # What a remote provider sent besides the text (turns, speaker scores).
        "provider_output": provider_output,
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
                    fallback_reason=fallback_reason,
                    model=model,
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
            run = run_metrics(
                transcript_id,
                conversation_id,
                provider=provider,
                model=model,
                fallback_reason=fallback_reason,
                attempts=attempts,
                tracks=[
                    (track.source.value, result, ms)
                    for (track, result), ms in zip(results, track_ms, strict=True)
                ],
                recognition_ms=recognition_ms,
                total_ms=round((time.monotonic() - began) * 1000),
            )
            for name, value in (run_extra or {}).items():
                setattr(run, name, value)
            session.add(run)
            record(
                session,
                actor_id=None,  # the pipeline, not a user
                action=AuditAction.CREATE,
                resource_type="transcript",
                resource_id=transcript_id,
                details={
                    "conversation_id": str(conversation_id),
                    "kind": TranscriptKind.RAW_ASR.value,
                    "model": model,
                    "provider": provider,
                    "segment_count": len(segments),
                    "replaces": str(replaces) if replaces else None,
                },
            )
            if fallback_reason is not None and fallback_reason != "not_allowed_for_cloud":
                # A provider failed and another one took over: admins should know
                # (credits, rate limits, an outage). Ids and reasons only.
                notify_admins(
                    session,
                    "asr_fallback",
                    {
                        "conversation_id": str(conversation_id),
                        "transcript_id": str(transcript_id),
                        "from": attempts[0]["provider"],
                        "to": provider,
                        "reason": fallback_reason,
                    },
                    conversation_id=conversation_id,
                )
            if billed and is_cloud:
                record_usage(
                    session, settings, billed, provider=provider, conversation_id=conversation_id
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
