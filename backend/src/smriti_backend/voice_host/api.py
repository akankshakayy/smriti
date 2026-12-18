"""The API the R730 voice-model runner calls (plan 10.60; service token of scope `voice`).

The token can only claim a `voice_embed` job of its organization, fetch the tracks that
job names while it holds the lease, renew the job (and hear that it was stopped), post
embeddings and numbers, and say it is done or failed. Every call is audited with counts
and sizes only (actor: none; the token id); a vector never reaches a log. A revoked or
unknown token, or a token of another scope, gets 401 (audited as denied).

- POST /worker/voice/claim -> 204, or the job (id, lease, tracks, clips, models)
- GET  /worker/voice/jobs/{id}/tracks/{track_id}     (X-Lease-Token)
- POST /worker/voice/jobs/{id}/heartbeat -> {"continue": false} once stopped
- POST /worker/voice/jobs/{id}/part      one model's embeddings (sealed, temporary)
- POST /worker/voice/jobs/{id}/done      -> the app's scoring stage is queued
- POST /worker/voice/jobs/{id}/fail      the error's type only; parts deleted
"""

import base64
import binascii
import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from smriti_backend.api.deps import AppJobQueue, AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.jobs import ClaimedJob, Job, JobStatus
from smriti_backend.remote_asr.models import SCOPE_VOICE, ServiceToken
from smriti_backend.remote_asr.service import find_token
from smriti_backend.storage import get_storage
from smriti_backend.voice_host import service

router = APIRouter(prefix="/worker/voice", tags=["remote worker"])
_bearer = HTTPBearer(auto_error=False)
CHUNK = 1 << 20
MAX_PART_BYTES = 64 << 20


def voice_token(
    db: DbSession,
    factory: SessionFactory,
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> ServiceToken:
    row = find_token(db, credentials.credentials) if credentials else None
    if row is None or row.scope != SCOPE_VOICE:
        record_now(
            factory,
            actor_id=None,
            action=AuditAction.READ,
            resource_type="service_token",
            outcome=AuditOutcome.DENIED,
            details={"reason": "unknown or revoked token" if credentials else "no token",
                     "api": "voice"},
            request=request,
        )  # fmt: skip
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            detail="invalid service token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    row.last_seen_at = datetime.now(UTC)
    db.commit()
    return row


Token = Annotated[ServiceToken, Depends(voice_token)]


def _audit(db: DbSession, token: ServiceToken, action: AuditAction, what: str, rid: object,
           **details: object) -> None:  # fmt: skip
    record(
        db,
        actor_id=None,
        action=action,
        resource_type=what,
        resource_id=rid,
        details={"service_token": str(token.id), **details},
    )


def _job(db: DbSession, token: ServiceToken, job_id: uuid.UUID) -> Job:
    job = db.get(Job, job_id, with_for_update=True)
    if job is None or job.stage != service.STAGE or job.organization_id != token.organization_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
    return job


def _held(db: DbSession, token: ServiceToken, job_id: uuid.UUID, lease: str,
          settings: AppSettings) -> Job:  # fmt: skip
    job = _job(db, token, job_id)
    if job.status != JobStatus.RUNNING or str(job.lease_token) != lease:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="this lease no longer holds the job")
    if service.expired(job, settings):
        raise HTTPException(status.HTTP_410_GONE, detail="the job expired")
    return job


def _numbers_only(value: object) -> bool:
    if isinstance(value, bool | int | float) or value is None:
        return True
    if isinstance(value, list):
        return all(_numbers_only(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and len(k) <= 200 and _numbers_only(v)
                   for k, v in value.items())  # fmt: skip
    return False


class TrackOut(BaseModel):
    track_id: uuid.UUID
    sha256: str


class ClaimOut(BaseModel):
    job_id: uuid.UUID
    lease_token: uuid.UUID
    heartbeat_seconds: float
    expires_at: datetime
    tracks: list[TrackOut]
    # What to embed: model names (and preprocessing), clip groups (track index and
    # times only), the public cohort, batch-diarizer sweeps, the faint / quality bars.
    work: dict[str, Any]


@router.post("/claim", response_model=ClaimOut, responses={204: {"description": "no work"}})
def claim(token: Token, db: DbSession, queue: AppJobQueue, settings: AppSettings
          ) -> ClaimOut | Response:  # fmt: skip
    if not service.enabled(settings):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="VOICE_EMBED_KEY not set")
    claimed = queue.claim_next(only_stages=[service.STAGE], organization_id=token.organization_id)
    if claimed is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    job = db.get(Job, claimed.id)
    assert job is not None
    host = dict(job.payload.get("host") or {})
    tracks = list(host.get("tracks", []))
    _audit(db, token, AuditAction.READ, "voice_embed_job", job.id, event="claimed",
           tracks=len(tracks), models=len(host.get("models", [])))  # fmt: skip
    expires = service.expires_at(job, settings)
    db.commit()
    return ClaimOut(
        job_id=claimed.id,
        lease_token=claimed.lease_token,
        heartbeat_seconds=settings.job_heartbeat_seconds,
        expires_at=expires,
        tracks=[TrackOut(track_id=t["id"], sha256=t["sha256"]) for t in tracks],
        work={k: v for k, v in host.items() if k != "tracks"},
    )


@router.get("/jobs/{job_id}/tracks/{track_id}")
def track_audio(job_id: uuid.UUID, track_id: uuid.UUID, token: Token, db: DbSession,
                settings: AppSettings, x_lease_token: Annotated[str, Header()]
                ) -> StreamingResponse:  # fmt: skip
    job = _held(db, token, job_id, x_lease_token, settings)
    # The meeting's current audio (an uploaded track, or a continued recording's
    # joined audio, 10.22): only the ones this job names.
    key = ((job.payload.get("private") or {}).get("track_keys") or {}).get(str(track_id))
    if key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="track not found")
    _audit(db, token, AuditAction.READ, "audio_track", track_id, job_id=str(job.id),
           purpose="voice_embed")  # fmt: skip
    db.commit()

    def stream() -> Any:  # noqa: ANN401
        with get_storage().open(key) as f:
            while chunk := f.read(CHUNK):
                yield chunk

    return StreamingResponse(stream(), media_type="application/octet-stream")


class LeaseIn(BaseModel):
    lease_token: str


class HeartbeatOut(BaseModel):
    model_config = {"populate_by_name": True}
    continue_: bool = Field(alias="continue")


@router.post("/jobs/{job_id}/heartbeat", response_model=HeartbeatOut, response_model_by_alias=True)
def heartbeat(job_id: uuid.UUID, body: LeaseIn, token: Token, db: DbSession,
              queue: AppJobQueue, settings: AppSettings) -> HeartbeatOut:  # fmt: skip
    job = _job(db, token, job_id)
    if (
        job.status != JobStatus.RUNNING
        or str(job.lease_token) != body.lease_token
        or service.expired(job, settings)
    ):
        db.rollback()
        return HeartbeatOut(continue_=False)
    claimed = ClaimedJob(job.id, job.stage, dict(job.payload), job.attempts, job.max_attempts,
                         job.lease_token)  # type: ignore[arg-type]  # fmt: skip
    db.rollback()
    return HeartbeatOut(continue_=queue.heartbeat(claimed))


class PartIn(BaseModel):
    lease_token: str
    # One model (and preprocessing) or "sweep": names, never meeting content.
    model: str = Field(max_length=200)
    pre: str = Field(default="none", max_length=20)
    dim: int = Field(default=0, ge=0, le=8192)
    # Clip keys (opaque, from the job) and their vectors: float32, base64, row-major.
    keys: list[str] = Field(default_factory=list, max_length=200_000)
    vectors: str = ""
    cohort_rows: int = Field(default=0, ge=0)
    cohort: str = ""  # public LibriSpeech voices only
    # Numbers only: per clip (seconds, faint seconds, quality), sweeps, metrics.
    features: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)


def _check_vectors(b64: str, rows: int, dim: int) -> None:
    if not rows:
        return
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="bad vectors") from exc
    if len(raw) != rows * dim * 4:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="bad vector size")


@router.post("/jobs/{job_id}/part", status_code=status.HTTP_202_ACCEPTED)
def part(job_id: uuid.UUID, body: PartIn, token: Token, db: DbSession,
         settings: AppSettings) -> dict[str, str]:  # fmt: skip
    job = _held(db, token, job_id, body.lease_token, settings)
    if not (_numbers_only(body.features) and _numbers_only(body.metrics)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="numbers only")
    _check_vectors(body.vectors, len(body.keys), body.dim)
    _check_vectors(body.cohort, body.cohort_rows, body.dim)
    data = json.dumps(body.model_dump(exclude={"lease_token"})).encode()
    if len(data) > MAX_PART_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="part too large")
    _name, size = service.add_part(db, get_storage(), settings, job, data)
    _audit(db, token, AuditAction.CREATE, "voice_embeddings", job.id, model=body.model,
           pre=body.pre, vectors=len(body.keys), cohort=body.cohort_rows, bytes=size)  # fmt: skip
    db.commit()
    return {"status": "accepted"}


class DoneIn(BaseModel):
    lease_token: str
    metrics: dict[str, Any] = Field(default_factory=dict)


@router.post("/jobs/{job_id}/done", status_code=status.HTTP_202_ACCEPTED)
def done(job_id: uuid.UUID, body: DoneIn, token: Token, db: DbSession, queue: AppJobQueue,
         settings: AppSettings) -> dict[str, str]:  # fmt: skip
    job = _held(db, token, job_id, body.lease_token, settings)
    if not _numbers_only(body.metrics):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="numbers only")
    job.payload = {**job.payload, "host_metrics": body.metrics}
    score_id = service.finish(db, queue, job)
    _audit(db, token, AuditAction.EDIT, "voice_embed_job", job.id, event="done",
           parts=len(job.payload.get("parts") or []), score_job_id=str(score_id))  # fmt: skip
    db.commit()
    return {"status": "accepted"}


class FailIn(BaseModel):
    lease_token: str
    error: str = Field(max_length=200)  # the error's type only


@router.post("/jobs/{job_id}/fail")
def fail(job_id: uuid.UUID, body: FailIn, token: Token, db: DbSession,
         settings: AppSettings) -> dict[str, str]:  # fmt: skip
    job = _job(db, token, job_id)
    if job.status != JobStatus.RUNNING or str(job.lease_token) != body.lease_token:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="this lease no longer holds the job")
    job.transition(JobStatus.FAILED)
    job.last_error = f"voice host: {body.error.split(':')[0][:80]}"
    job.finished_at = datetime.now(UTC)
    job.lease_token = job.lease_expires_at = None
    removed = service.purge(db, get_storage(), job, "failed")
    _audit(db, token, AuditAction.EDIT, "voice_embed_job", job.id, event="failed",
           deleted_parts=removed)  # fmt: skip
    db.commit()
    return {"status": "failed"}
