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
import math
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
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
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.metrics.collect import run_metrics
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.runs.service import raw_written
from smriti_backend.settings import Settings, get_settings
from smriti_backend.storage import Storage
from smriti_worker.asr import (
    AsrResult,
    ProviderUnavailable,
    Transcriber,
    provider_of,
    shifted_segment,
)

logger = logging.getLogger(__name__)


class TranscriptionInputError(Exception):
    """The conversation cannot be transcribed as it stands; retrying will not help."""


@dataclass(frozen=True)
class _Track:
    id: uuid.UUID
    source: TrackSource
    storage_key: str
    sha256: str
    # Recording part (plan 10.22): 0 for the first recording.
    part: int = 0


@dataclass(frozen=True)
class Work:
    """What a transcription job does (plan 10.22): the tracks to recognize now, how
    many recording parts the new raw version covers, and the raw version whose lines
    are kept for the parts before (None: everything is transcribed)."""

    tracks: list[_Track]
    audio_parts: int = 1
    base_id: uuid.UUID | None = None


# A transcription of the same meeting still under way: a job for a later part waits.
EARLIER_STAGES = ("transcribe_indic", "ingest_transcription")
WAIT_FOR_EARLIER_SECONDS = 60


def _newest_raw(session: Session, conversation_id: uuid.UUID) -> Transcript | None:
    stmt = (
        select(Transcript)
        .where(
            Transcript.conversation_id == conversation_id,
            Transcript.kind == TranscriptKind.RAW_ASR,
        )
        .order_by(Transcript.created_at.desc(), Transcript.id)
    )
    return session.scalars(stmt).first()


def latest_raw_transcript_id(session: Session, conversation_id: uuid.UUID) -> uuid.UUID | None:
    """The newest raw ASR version of the conversation, if any."""
    newest = _newest_raw(session, conversation_id)
    return newest.id if newest else None


def _already_done(
    session: Session, conversation_id: uuid.UUID, replaces: uuid.UUID | None, audio_parts: int = 1
) -> bool:
    """A transcription is done once the newest raw version covers its parts; a
    re-transcription once the version it replaces is no longer the newest."""
    latest = _newest_raw(session, conversation_id)
    if replaces is None:
        return latest is not None and latest.audio_parts >= audio_parts
    return latest is None or latest.id != replaces


def closed_parts(conversation: Conversation) -> int:
    """Parts whose recording is finished (the last one is open while recording)."""
    parts = conversation.recording_parts or 1
    return parts if conversation.recording_completed_at is not None else parts - 1


def load_work(
    sessions: sessionmaker[Session],
    conversation_id: uuid.UUID,
    replaces: uuid.UUID | None,
    parts: Sequence[int] | None = None,
    base_id: uuid.UUID | None = None,
) -> Work | None:
    """What to transcribe, or None if the job's version already exists. `parts` (with
    `base_id`) fixes them, for a result that comes back from the Indic worker."""
    with sessions() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise TranscriptionInputError(f"conversation {conversation_id} not found")
        closed = closed_parts(conversation)
        if closed <= 0:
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
        have = session.scalars(
            select(AudioTrack.part).where(AudioTrack.conversation_id == conversation_id)
        ).all()
        if not have:
            raise TranscriptionInputError(f"conversation {conversation_id} has no audio tracks")
        if parts is not None:
            wanted = sorted(set(parts))
            audio_parts = wanted[-1] + 1
        else:
            audio_parts = min(closed, max(have) + 1)
            base = None
            if replaces is None:
                newest = _newest_raw(session, conversation_id)
                if newest is not None and newest.audio_parts < audio_parts:
                    base = newest
            base_id = base.id if base else None
            wanted = list(range(base.audio_parts if base else 0, audio_parts))
        if _already_done(session, conversation_id, replaces, audio_parts):
            return None
        tracks = session.scalars(
            select(AudioTrack)
            .where(AudioTrack.conversation_id == conversation_id, AudioTrack.part.in_(wanted))
            .order_by(AudioTrack.part, AudioTrack.source)
        ).all()
        return Work(
            [_Track(t.id, t.source, t.storage_key, t.sha256, t.part) for t in tracks],
            audio_parts,
            base_id,
        )


def load_tracks(
    sessions: sessionmaker[Session], conversation_id: uuid.UUID, replaces: uuid.UUID | None
) -> list[_Track] | None:
    """The tracks to transcribe, or None if the job's version already exists."""
    work = load_work(sessions, conversation_id, replaces)
    return None if work is None else work.tracks


def earlier_transcription_running(
    sessions: sessionmaker[Session], conversation_id: uuid.UUID
) -> bool:
    """The Indic worker (or its result's ingestion) is still on this meeting's earlier
    audio: a job for a later part waits for it instead of transcribing it twice."""
    with sessions() as db:
        return (
            db.scalar(
                select(Job.id).where(
                    Job.conversation_id == conversation_id,
                    Job.stage.in_(EARLIER_STAGES),
                    Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
                )
            )
            is not None
        )


def wait_for_earlier(queue: JobQueue, sessions: sessionmaker[Session], payload: dict) -> uuid.UUID:
    """Queue this job again a minute from now (no attempt used)."""
    with sessions.begin() as db:
        job_id = queue.enqueue("transcribe", payload, session=db)
        db.flush()
        job = db.get(Job, job_id)
        if job is not None:
            job.run_after = datetime.now(UTC) + timedelta(seconds=WAIT_FOR_EARLIER_SECONDS)
    return job_id


def shift(result: AsrResult, offset_ms: int) -> AsrResult:
    """A later part's result on the joined timeline."""
    if not offset_ms:
        return result
    return replace(result, segments=[shifted_segment(s, offset_ms) for s in result.segments])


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
    run_id: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """Create a raw ASR transcript version and enqueue the `diarize` stage in the
    same transaction. With `replaces`, a new version next to that one. Returns its
    id, or None if it already existed (a retried job is a no-op)."""
    work = load_work(sessions, conversation_id, replaces)
    if work is None:
        logger.info("conversation %s: raw transcript already done", conversation_id)
        return None
    tracks = work.tracks
    offsets = part_offsets(sessions, storage, conversation_id, work.audio_parts)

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
                    result = candidate.transcribe(audio)
                results.append((track, shift(result, offsets[track.part])))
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
        audio_parts=work.audio_parts,
        base_id=work.base_id,
        run_id=run_id,
    )


def part_offsets(
    sessions: sessionmaker[Session], storage: Storage, conversation_id: uuid.UUID, parts: int
) -> list[int]:
    """Where each part starts on the meeting's timeline (joining the parts first)."""
    if parts <= 1:
        return [0]
    from smriti_worker.joining import ensure_joined

    return ensure_joined(sessions, storage, conversation_id, parts).offsets_ms


def line_confidence(avg_logprob: float | None) -> float | None:
    """A line's confidence (10.37): exp of its tokens' mean log-probability, i.e. the
    geometric mean of their probabilities; None when the engine gives none."""
    if avg_logprob is None:
        return None
    return round(min(1.0, math.exp(avg_logprob)), 4)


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
    audio_parts: int = 1,
    base_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    handled_windows: list[dict[str, Any]] | None = None,
) -> uuid.UUID | None:
    """Write the raw version (Storage + rows), its metrics and the audit entries, and
    queue `diarize`, in one transaction. Also used for the Indic worker's result
    (`provider_output`: its turns and speaker scores; `run_extra`: peak memory,
    threads). With `base_id` (plan 10.22), the lines of that raw version (the parts
    before) are kept as they are and the new parts' lines added after them. None if
    the version already exists."""
    # Why the first provider did not make it (None: it did).
    fallback_reason = next((a["reason"] for a in attempts if a["outcome"] != "used"), None)
    billed = sum(r.billed_seconds or 0.0 for _, r in results)

    transcript_id = uuid.uuid4()
    raw_key = f"conversations/{conversation_id}/transcripts/{transcript_id}/raw_asr.json"
    kept_tracks: list[dict[str, Any]] = []
    if base_id is not None:
        with sessions() as session:
            base_key = session.scalar(
                select(Transcript.raw_output_key).where(Transcript.id == base_id)
            )
        if base_key is None:
            raise TranscriptionInputError(f"raw version {base_id} has no stored output")
        with storage.open(base_key) as f:
            kept_tracks = [{"part": 0, **t} for t in json.load(f)["tracks"]]
    raw = {
        "transcript_id": str(transcript_id),
        "conversation_id": str(conversation_id),
        "model": model,
        "provider": provider,
        # Every provider tried, in order, and why it was skipped or not used (4.11).
        "attempts": attempts,
        "fallback_reason": fallback_reason,
        "replaces": str(replaces) if replaces else None,
        # Recording parts covered (plan 10.22) and the version the earlier ones are from.
        "audio_parts": audio_parts,
        "base": str(base_id) if base_id else None,
        "tracks": [
            *kept_tracks,
            *(
                {
                    "track_id": str(track.id),
                    "source": track.source.value,
                    "part": track.part,
                    "audio_sha256": track.sha256,
                    **result.to_dict(),
                }
                for track, result in results
            ),
        ],
        # What a remote provider sent besides the text (turns, speaker scores).
        "provider_output": provider_output,
    }
    storage.save(raw_key, json.dumps(raw, ensure_ascii=False).encode())

    try:
        with sessions.begin() as session:
            if _already_done(session, conversation_id, replaces, audio_parts):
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
                    audio_parts=audio_parts,
                    handled_windows=handled_windows or None,
                )
            )
            session.flush()
            kept = keep_lines(session, base_id, conversation_id, transcript_id)
            # Run again (10.62): the run's version waits to be compared and chosen;
            # any other new version (more audio, a model chosen now) becomes current.
            raw_written(session, conversation_id, transcript_id, run_id)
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
                        confidence=line_confidence(segment.avg_logprob),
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
            queue.enqueue(
                "diarize",
                {
                    "conversation_id": str(conversation_id),
                    **({"run_id": str(run_id)} if run_id else {}),
                },
                session=session,
            )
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
                    "segment_count": len(segments) + kept,
                    "replaces": str(replaces) if replaces else None,
                    "audio_parts": audio_parts,
                    "kept_from": str(base_id) if base_id else None,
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


def keep_lines(
    session: Session,
    base_id: uuid.UUID | None,
    conversation_id: uuid.UUID,
    transcript_id: uuid.UUID,
) -> int:
    """Copy the base raw version's lines (and their word confidences) into the new
    one, unchanged (plan 10.22). Returns how many."""
    if base_id is None:
        return 0
    from smriti_backend.conversations.confidence import SegmentWords

    old = session.scalars(
        select(TranscriptSegment).where(TranscriptSegment.transcript_id == base_id)
    ).all()
    new_ids = {s.id: uuid.uuid4() for s in old}
    session.add_all(
        TranscriptSegment(
            id=new_ids[s.id],
            conversation_id=conversation_id,
            transcript_id=transcript_id,
            source=s.source,
            language=s.language,
            start_ms=s.start_ms,
            end_ms=s.end_ms,
            text=s.text,
            confidence=s.confidence,
        )
        for s in old
    )
    session.flush()
    words = session.scalars(select(SegmentWords).where(SegmentWords.transcript_id == base_id)).all()
    session.add_all(
        SegmentWords(segment_id=new_ids[w.segment_id], transcript_id=transcript_id, words=w.words)
        for w in words
        if w.segment_id in new_ids
    )
    return len(old)
