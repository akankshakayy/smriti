"""The API the Indic worker calls (service token, `Authorization: Bearer <token>`).

The token can only do this: claim its organization's remote transcription jobs,
fetch the audio of a job it holds, renew the job (and hear that it was cancelled),
and send back the result or a failure. Every claim, audio fetch, result and failure
is audited (actor: none; the token id in the details). A revoked or unknown token
gets 401 (audited as denied); another organization's job answers 404.

- POST /worker/transcription/claim -> 204, or the job (id, lease, tracks, settings)
- GET  /worker/transcription/jobs/{id}/tracks/{track_id}   (X-Lease-Token)
- POST /worker/transcription/jobs/{id}/heartbeat -> {"continue": false} once the job
  was cancelled or is no longer this worker's
- POST /worker/transcription/jobs/{id}/result
- POST /worker/transcription/jobs/{id}/fail
- GET  /worker/transcription/jobs/{id}/live      a live job (10.23): chunks received
  per source, whether the recording is complete, and then its tracks
- GET  /worker/transcription/jobs/{id}/live/{source}/chunks?start=&end=   those chunks
  joined (chunk 0 holds the container header)
"""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select

from smriti_backend.api.deps import AppJobQueue, AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import ClaimedJob, Job, JobStatus
from smriti_backend.recordings.models import AudioTrack, TrackChunk, TrackSource
from smriti_backend.remote_asr.models import SCOPE_TRANSCRIPTION, ServiceToken
from smriti_backend.remote_asr.service import (
    DIARIZE_STAGES,
    EVAL_STAGE,
    INGEST_STAGE,
    PROVIDER,
    REMOTE_STAGE,
    REMOTE_STAGES,
    find_token,
    hand_over,
    job_parts,
    result_key,
    strip_embeddings,
)
from smriti_backend.speaker_id.attendees import speaker_hint
from smriti_backend.speaker_id.matching import score_speakers
from smriti_backend.speaker_versions import service as speaker_versions
from smriti_backend.storage import get_storage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/worker/transcription", tags=["remote worker"])
_bearer = HTTPBearer(auto_error=False)
CHUNK = 1 << 20


def service_token(
    db: DbSession,
    factory: SessionFactory,
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> ServiceToken:
    row = find_token(db, credentials.credentials) if credentials else None
    if row is None or row.scope != SCOPE_TRANSCRIPTION:
        record_now(
            factory,
            actor_id=None,
            action=AuditAction.READ,
            resource_type="service_token",
            outcome=AuditOutcome.DENIED,
            details={"reason": "unknown or revoked token" if credentials else "no token"},
            request=request,
        )
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            detail="invalid service token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    row.last_seen_at = datetime.now(UTC)
    db.commit()
    return row


Token = Annotated[ServiceToken, Depends(service_token)]


def _audit(
    db: DbSession, token: ServiceToken, action: AuditAction, what: str, rid: object, **d: object
) -> None:
    record(
        db,
        actor_id=None,
        action=action,
        resource_type=what,
        resource_id=rid,
        details={"service_token": str(token.id), **d},
    )


def _held_job(db: DbSession, token: ServiceToken, job_id: uuid.UUID, lease: str) -> Job:
    """The job, locked, if it is this organization's remote job and the lease holds."""
    job = db.get(Job, job_id, with_for_update=True)
    if (
        job is None
        or job.stage not in REMOTE_STAGES
        or job.organization_id != token.organization_id
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
    if job.status != JobStatus.RUNNING or str(job.lease_token) != lease:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="this lease no longer holds the job")
    return job


def _claimed(job: Job) -> ClaimedJob:
    assert job.lease_token is not None
    return ClaimedJob(
        job.id, job.stage, dict(job.payload), job.attempts, job.max_attempts, job.lease_token
    )


class TrackOut(BaseModel):
    track_id: uuid.UUID
    source: str
    sha256: str
    size_bytes: int | None


class ClaimOut(BaseModel):
    job_id: uuid.UUID
    lease_token: uuid.UUID
    conversation_id: uuid.UUID
    meeting_type: str
    attempt: int
    tracks: list[TrackOut]
    # How to cut and pad speaker turns (from the app's settings).
    pad_ms: int
    merge_gap_ms: int
    max_cut_seconds: float
    max_speaker_seconds: float
    heartbeat_seconds: float
    # How many people spoke (10.20): a target for diarization, not a cap.
    num_speakers_hint: int | None = None
    # Transcribed while it is recorded (10.23): no tracks yet; see /live.
    live: bool = False


@router.post("/claim", response_model=ClaimOut, responses={204: {"description": "no work"}})
def claim(
    token: Token,
    db: DbSession,
    queue: AppJobQueue,
    settings: AppSettings,
    stage: Literal[
        "transcribe_indic",
        "transcribe_indic_eval",
        "transliterate",
        "diarize_candidate",
        "separate_live",
        "separate_batch",
    ] = REMOTE_STAGE,
) -> ClaimOut | Response:
    claimed = queue.claim_next(only_stages=[stage], organization_id=token.organization_id)
    if claimed is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    cid = uuid.UUID(claimed.payload["conversation_id"])
    conversation = db.get(Conversation, cid)
    if stage in DIARIZE_STAGES:
        held = db.get(Job, claimed.id)
        if held is not None:
            speaker_versions.mark_separating(db, held)
    tracks = db.scalars(
        select(AudioTrack)
        .where(
            AudioTrack.conversation_id == cid,
            AudioTrack.part.in_(job_parts(claimed.payload)),
        )
        .order_by(AudioTrack.part, AudioTrack.source)
    ).all()
    _audit(
        db, token, AuditAction.READ, "remote_job", claimed.id, event="claimed", tracks=len(tracks)
    )
    db.commit()
    return ClaimOut(
        job_id=claimed.id,
        lease_token=claimed.lease_token,
        conversation_id=cid,
        meeting_type=conversation.meeting_type.value if conversation else "in_room",
        attempt=claimed.attempts,
        tracks=[
            TrackOut(
                track_id=t.id,
                source=t.source.value,
                sha256=t.sha256,
                size_bytes=getattr(t, "size_bytes", None),
            )
            for t in tracks
        ],
        pad_ms=settings.indic_worker_pad_ms,
        merge_gap_ms=settings.indic_worker_merge_gap_ms,
        max_cut_seconds=settings.indic_worker_max_cut_seconds,
        max_speaker_seconds=settings.speaker_match_max_seconds,
        heartbeat_seconds=settings.job_heartbeat_seconds,
        num_speakers_hint=(
            claimed.payload.get("num_speakers")
            if stage in DIARIZE_STAGES
            else (speaker_hint(db, conversation) if conversation else None)
        ),
        live=bool(claimed.payload.get("live")),
    )


@router.get("/jobs/{job_id}/tracks/{track_id}")
def track_audio(
    job_id: uuid.UUID,
    track_id: uuid.UUID,
    token: Token,
    db: DbSession,
    x_lease_token: Annotated[str, Header()],
) -> StreamingResponse:
    job = _held_job(db, token, job_id, x_lease_token)
    track = db.get(AudioTrack, track_id)
    if (
        track is None
        or str(track.conversation_id) != job.payload["conversation_id"]
        or track.part not in job_parts(job.payload)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="track not found")
    _audit(db, token, AuditAction.READ, "audio_track", track.id, job_id=str(job.id))
    key = track.storage_key
    db.commit()

    def stream() -> Any:  # noqa: ANN401
        with get_storage().open(key) as f:
            while chunk := f.read(CHUNK):
                yield chunk

    return StreamingResponse(stream(), media_type="application/octet-stream")


class LiveSourceOut(BaseModel):
    chunks: int  # chunks 0..chunks-1 are there
    content_type: str | None


class LiveOut(BaseModel):
    sources: dict[str, LiveSourceOut]
    complete: bool
    tracks: list[TrackOut]
    # How many people spoke, as known NOW (10.70): the claim's hint is from the first
    # chunk, before anyone added attendees or the speaker count.
    num_speakers_hint: int | None = None


def _live_part(job: Job) -> int:
    if not job.payload.get("live"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="not a live job")
    return job_parts(job.payload)[0]


@router.get("/jobs/{job_id}/live", response_model=LiveOut)
def live_state(
    job_id: uuid.UUID, token: Token, db: DbSession, x_lease_token: Annotated[str, Header()]
) -> LiveOut:
    job = _held_job(db, token, job_id, x_lease_token)
    part = _live_part(job)
    cid = uuid.UUID(job.payload["conversation_id"])
    conversation = db.get(Conversation, cid)
    chunks = db.scalars(
        select(TrackChunk)
        .where(TrackChunk.conversation_id == cid, TrackChunk.part == part)
        .order_by(TrackChunk.source, TrackChunk.index)
    ).all()
    sources: dict[str, LiveSourceOut] = {}
    for c in chunks:
        s = sources.setdefault(c.source.value, LiveSourceOut(chunks=0, content_type=c.content_type))
        if c.index == s.chunks:  # only an unbroken run from 0
            s.chunks += 1
    complete = conversation is not None and (
        conversation.recording_parts - 1 > part or conversation.recording_completed_at is not None
    )
    tracks = (
        db.scalars(
            select(AudioTrack)
            .where(AudioTrack.conversation_id == cid, AudioTrack.part == part)
            .order_by(AudioTrack.source)
        ).all()
        if complete
        else []
    )
    hint = speaker_hint(db, conversation) if conversation is not None else None
    db.commit()
    return LiveOut(
        sources=sources,
        complete=complete,
        num_speakers_hint=hint,
        tracks=[
            TrackOut(track_id=t.id, source=t.source.value, sha256=t.sha256, size_bytes=t.size_bytes)
            for t in tracks
        ],
    )


@router.get("/jobs/{job_id}/live/{source}/chunks")
def live_chunks(
    job_id: uuid.UUID,
    source: TrackSource,
    token: Token,
    db: DbSession,
    x_lease_token: Annotated[str, Header()],
    start: Annotated[int, Query(ge=0)] = 0,
    end: Annotated[int, Query(ge=1)] = 1,
) -> StreamingResponse:
    job = _held_job(db, token, job_id, x_lease_token)
    part = _live_part(job)
    rows = db.scalars(
        select(TrackChunk)
        .where(
            TrackChunk.conversation_id == uuid.UUID(job.payload["conversation_id"]),
            TrackChunk.source == source,
            TrackChunk.part == part,
            TrackChunk.index >= start,
            TrackChunk.index < end,
        )
        .order_by(TrackChunk.index)
    ).all()
    if [c.index for c in rows] != list(range(start, end)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="chunks not found")
    _audit(
        db,
        token,
        AuditAction.READ,
        "track_chunks",
        job.conversation_id,
        job_id=str(job.id),
        source=source.value,
        start=start,
        end=end,
    )
    keys = [c.storage_key for c in rows]
    db.commit()

    def stream() -> Any:  # noqa: ANN401
        for key in keys:
            with get_storage().open(key) as f:
                while chunk := f.read(CHUNK):
                    yield chunk

    return StreamingResponse(stream(), media_type="application/octet-stream")


class LeaseIn(BaseModel):
    lease_token: str


class HeartbeatOut(BaseModel):
    # False: stop now (cancelled, timed out or handed to someone else).
    model_config = {"populate_by_name": True}
    continue_: bool = Field(alias="continue")


@router.post("/jobs/{job_id}/heartbeat", response_model=HeartbeatOut, response_model_by_alias=True)
def heartbeat(
    job_id: uuid.UUID, body: LeaseIn, token: Token, db: DbSession, queue: AppJobQueue
) -> HeartbeatOut:
    job = db.get(Job, job_id)
    if (
        job is None
        or job.stage not in REMOTE_STAGES
        or job.organization_id != token.organization_id
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
    if job.status != JobStatus.RUNNING or str(job.lease_token) != body.lease_token:
        return HeartbeatOut(continue_=False)
    claimed = _claimed(job)
    db.rollback()
    return HeartbeatOut(continue_=queue.heartbeat(claimed))


class SegmentIn(BaseModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    text: str = Field(max_length=20_000)
    speaker: int | None = None
    window_token_limit_reached: bool = False
    replacement_chars_removed: int = 0
    # 10.37: the tokens' mean log-probability (the line's confidence); None from an
    # older worker or an engine without token probabilities.
    avg_logprob: float | None = Field(default=None, le=0)


class TurnIn(BaseModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    speaker: int


class SpeakerIn(BaseModel):
    speaker: int
    seconds: float = Field(ge=0)
    # Used for voice matching in memory, never stored.
    embedding: list[float] = Field(min_length=8, max_length=4096)


class HandledIn(BaseModel):
    """Where the separation library stopped, and what was done instead (10.78)."""

    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    how: Literal["retried", "simple"]


class ResultTrackIn(BaseModel):
    track_id: uuid.UUID
    source: str
    language: str | None = None
    duration_ms: int = Field(ge=0)
    recognition_ms: int = Field(ge=0)
    segments: list[SegmentIn] = Field(max_length=100_000)
    turns: list[TurnIn] = Field(max_length=100_000)
    speakers: list[SpeakerIn] = Field(default_factory=list, max_length=200)
    handled_windows: list[HandledIn] = Field(default_factory=list, max_length=10_000)


class ResultIn(BaseModel):
    lease_token: str
    model: str = Field(max_length=200)
    diarization_model: str = Field(max_length=200)
    embedding_model: str = Field(max_length=200)
    # Two sources per recording part (plan 10.22).
    tracks: list[ResultTrackIn] = Field(max_length=32)
    # Numbers only: seconds per step, peak memory, threads, cuts.
    metrics: dict[str, float | int | str | None] = Field(default_factory=dict)


@router.post("/jobs/{job_id}/result", status_code=status.HTTP_202_ACCEPTED)
def result(
    job_id: uuid.UUID,
    body: ResultIn,
    token: Token,
    db: DbSession,
    queue: AppJobQueue,
    settings: AppSettings,
) -> dict[str, str]:
    job = _held_job(db, token, job_id, body.lease_token)
    cid = uuid.UUID(job.payload["conversation_id"])
    own = {
        t.id: t.source.value
        for t in db.scalars(
            select(AudioTrack).where(
                AudioTrack.conversation_id == cid, AudioTrack.part.in_(job_parts(job.payload))
            )
        )
    }
    for t in body.tracks:
        if own.get(t.track_id) != t.source:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="unknown track")
    # Voice matching now, in memory: only the scores are kept (10.17).
    scores = score_speakers(
        db,
        cid,
        [
            {
                "source": t.source,
                "speaker": sp.speaker,
                "seconds": sp.seconds,
                "embedding": sp.embedding,
            }
            for t in body.tracks
            for sp in t.speakers
        ],
        body.embedding_model,
        settings,
    )
    tracks = strip_embeddings([t.model_dump(mode="json") for t in body.tracks])
    stored = {
        "job_id": str(job.id),
        "provider": PROVIDER,
        "model": body.model,
        "diarization_model": body.diarization_model,
        "embedding_model": body.embedding_model,
        "replaces": job.payload.get("replaces"),
        "tracks": tracks,
        "speaker_scores": scores,
        "metrics": body.metrics,
    }
    key = result_key(cid, job.id)
    get_storage().save(key, json.dumps(stored, ensure_ascii=False).encode(), overwrite=True)
    job.transition(JobStatus.SUCCEEDED)
    job.finished_at = datetime.now(UTC)
    job.last_error = None
    job.lease_token = job.lease_expires_at = None
    queue.enqueue(
        INGEST_STAGE,
        {
            "conversation_id": str(cid),
            "result_key": key,
            "replaces": job.payload.get("replaces"),
            "remote_job_id": str(job.id),
            "parts": job_parts(job.payload),
            "base": job.payload.get("base"),
            "run_id": job.payload.get("run_id"),
        },
        session=db,
    )
    _audit(
        db,
        token,
        AuditAction.CREATE,
        "remote_job",
        job.id,
        event="result",
        tracks=len(body.tracks),
        segments=sum(len(t.segments) for t in body.tracks),
        speakers=sum(len(t.speakers) for t in body.tracks),
    )
    db.commit()
    return {"status": "accepted"}


class EvaluationIn(BaseModel):
    lease_token: str
    model: str = Field(max_length=200)
    # Numbers only (words, repetition share, agreement, seconds) per track.
    tracks: list[dict[str, Any]] = Field(max_length=4)


def _numbers_only(value: object) -> bool:
    if isinstance(value, dict):
        return all(isinstance(k, str) and _numbers_only(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_numbers_only(v) for v in value)
    return value is None or isinstance(value, (int, float, bool)) or value in ("mic", "system")


@router.post("/jobs/{job_id}/evaluation", status_code=status.HTTP_202_ACCEPTED)
def evaluation(
    job_id: uuid.UUID, body: EvaluationIn, token: Token, db: DbSession
) -> dict[str, str]:
    """The enhancement trial's numbers (10.21): stored (Storage + audit), nothing else."""
    job = _held_job(db, token, job_id, body.lease_token)
    if job.stage != EVAL_STAGE:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="not an evaluation job")
    if not _numbers_only(body.tracks):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="numbers only")
    cid = job.payload["conversation_id"]
    key = f"conversations/{cid}/eval/{job.id}.json"
    get_storage().save(
        key, json.dumps({"model": body.model, "tracks": body.tracks}).encode(), overwrite=True
    )
    job.transition(JobStatus.SUCCEEDED)
    job.finished_at = datetime.now(UTC)
    job.lease_token = job.lease_expires_at = None
    _audit(db, token, AuditAction.CREATE, "enhancement_trial", job.id, tracks=body.tracks)
    db.commit()
    return {"status": "accepted"}


class DiarizationIn(BaseModel):
    lease_token: str
    model: str = Field(max_length=120)
    # {source: [[start_ms, end_ms, speaker index], ...]}: times and numbers only.
    turns: dict[Literal["mic", "system"], list[tuple[int, int, int]]]
    metrics: dict[str, Any] = Field(default_factory=dict)


@router.post("/jobs/{job_id}/diarization", status_code=status.HTTP_202_ACCEPTED)
def diarization(
    job_id: uuid.UUID, body: DiarizationIn, token: Token, db: DbSession, queue: AppJobQueue
) -> dict[str, str]:
    """Another diarizer's turns for a new speaker version (10.58): stored, then the
    app's worker matches each voice against the enrolled people."""
    job = _held_job(db, token, job_id, body.lease_token)
    if job.stage not in DIARIZE_STAGES:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="not a diarization job")
    if not _numbers_only(body.metrics):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="numbers only")
    version = speaker_versions.ingest(
        db,
        get_storage(),
        queue,
        job,
        {k: [list(t) for t in v] for k, v in body.turns.items()},
        body.metrics,
    )
    job.transition(JobStatus.SUCCEEDED)
    job.finished_at = datetime.now(UTC)
    job.lease_token = job.lease_expires_at = None
    _audit(
        db,
        token,
        AuditAction.CREATE,
        "speaker_version",
        version.id,
        turns=sum(len(v) for v in body.turns.values()),
        voices=version.summary.get("voices_found"),
    )
    db.commit()
    return {"status": "accepted"}


class FailIn(BaseModel):
    lease_token: str
    # The error type and a short reason (no meeting content).
    error: str = Field(max_length=2000)
    retryable: bool = True


@router.post("/jobs/{job_id}/fail")
def fail(
    job_id: uuid.UUID,
    body: FailIn,
    token: Token,
    db: DbSession,
    queue: AppJobQueue,
    settings: AppSettings,
) -> dict[str, str]:
    job = _held_job(db, token, job_id, body.lease_token)
    claimed = _claimed(job)
    db.rollback()
    outcome = queue.mark_failed(claimed, f"indic worker: {body.error}", retryable=body.retryable)
    final = "retry" if outcome == JobStatus.PENDING else "failed"
    if outcome == JobStatus.FAILED:
        job = db.get(Job, job_id, with_for_update=True)
        assert job is not None
        if job.stage in DIARIZE_STAGES:
            speaker_versions.fail(db, uuid.UUID(job.payload["version_id"]), body.error)
        elif job.stage == REMOTE_STAGE:
            # 10.61: with ASR_FALLBACK_MODE=wait the failure stays visible on the
            # meeting page (run it again with Indic-Transcribe or choose another model).
            hand_over(
                db,
                queue,
                job,
                "worker_failed",
                cancel=False,
                fallback=settings.asr_fallback_mode == "auto",
            )
    _audit(db, token, AuditAction.EDIT, "remote_job", job_id, event="failed", outcome=final)
    db.commit()
    return {"status": final}


# --- The Roman view (10.29): IndicXlit candidates for a meeting's words -----------------


class WordsOut(BaseModel):
    words: list[str]


@router.get("/jobs/{job_id}/words", response_model=WordsOut)
def transliteration_words(
    job_id: uuid.UUID, token: Token, db: DbSession, x_lease_token: Annotated[str, Header()]
) -> WordsOut:
    """The distinct Devanagari words of the meeting's current redacted lines: words
    only, no lines, no order."""
    from smriti_backend.pii.service import redacted_texts
    from smriti_backend.remote_asr.service import TRANSLIT_STAGE
    from smriti_backend.scripts_view.romanize import devanagari_words
    from smriti_backend.scripts_view.service import current_segments

    job = _held_job(db, token, job_id, x_lease_token)
    if job.stage != TRANSLIT_STAGE:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="not a transliteration job")
    segments = current_segments(db, uuid.UUID(job.payload["conversation_id"]))
    words = devanagari_words(redacted_texts(db, segments).values())
    _audit(
        db,
        token,
        AuditAction.READ,
        "transcript_words",
        job.conversation_id,
        job_id=str(job.id),
        words=len(words),
    )
    db.commit()
    return WordsOut(words=words)


class TransliterationIn(BaseModel):
    lease_token: str
    model: str = Field(max_length=120)
    # word -> candidates, best first (IndicXlit's top-k)
    candidates: dict[str, list[str]]


@router.post("/jobs/{job_id}/transliteration", status_code=status.HTTP_202_ACCEPTED)
def transliteration(
    job_id: uuid.UUID, body: TransliterationIn, token: Token, db: DbSession, queue: AppJobQueue
) -> dict[str, Any]:
    """Make the Roman view again with the worker's candidates and finish the job."""
    from smriti_backend.remote_asr.service import TRANSLIT_STAGE
    from smriti_backend.scripts_view.romanize import VERSION
    from smriti_backend.scripts_view.service import save_roman

    job = _held_job(db, token, job_id, body.lease_token)
    if job.stage != TRANSLIT_STAGE:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="not a transliteration job")
    candidates = {
        w: [c for c in cands[:8] if isinstance(c, str) and len(c) <= 80]
        for w, cands in list(body.candidates.items())[:50_000]
    }
    counts = save_roman(
        db, uuid.UUID(job.payload["conversation_id"]), candidates, f"{body.model}+{VERSION}"
    )
    job.transition(JobStatus.SUCCEEDED)
    job.finished_at = datetime.now(UTC)
    job.last_error = None
    job.lease_token = job.lease_expires_at = None
    _audit(
        db,
        token,
        AuditAction.CREATE,
        "segment_scripts",
        job.conversation_id,
        job_id=str(job.id),
        script="roman",
        model=body.model,
        **counts,
    )
    from smriti_backend.search.reindex import request_reindex

    request_reindex(db, queue, uuid.UUID(job.payload["conversation_id"]))
    db.commit()
    return {"status": "accepted", **counts}
