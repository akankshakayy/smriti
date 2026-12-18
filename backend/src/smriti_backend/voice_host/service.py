"""Voice evals whose voice models run on the R730 host, never in the app (plan 10.60).

`voice_eval` and `voice_diag` plan their work in the app's worker without loading a
model or any audio: which stretches of which tracks to embed (clips), with which
models. They queue a `voice_embed` job that only the host runner
(`python -m smriti_worker voice-host`, a service token of scope `voice`) claims. The
host fetches the tracks while holding the lease, loads ONE model per child process
(its peak memory is measured there), embeds the clips and posts the vectors back,
one part per model. When it is done the app queues `voice_score` (app worker, numpy
only), which reads the parts, deletes them and computes the numbers.

The embeddings are **temporary working data, never kept** (an exception to "speaker
embeddings are never stored", like the LLM relay's temporary rows):

- sealed with AES-256-GCM under VOICE_EMBED_KEY (a key of their own, never the
  voiceprint key), the job and part bound as associated data;
- only the voice runner's token can post them; logs and audit carry counts, sizes and
  timings only, never a vector;
- deleted as soon as the scoring stage has read them, and also: when the embed or
  scoring job fails or is cancelled, at every start-up of the app (unfinished voice
  jobs are failed), when a meeting they come from is deleted, and VOICE_EMBED_MAX_HOURS
  (24) after the job was queued whatever happens (`purge_stale`, every minute);
- used only to score their own job. Guests' (not-enrolled) speech is never kept as a
  voiceprint and never compared across meetings: the cohort for score normalization
  is public voices only.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.jobs import Job, JobQueue
from smriti_backend.jobs.states import JobStatus
from smriti_backend.settings import Settings
from smriti_backend.storage import Storage

logger = logging.getLogger(__name__)

STAGE = "voice_embed"  # claimed by the host runner only
SCORE_STAGE = "voice_score"  # app worker, numpy only
PREFIX = "voice-embed"
NONCE = 12
OPEN = (JobStatus.PENDING, JobStatus.RUNNING)


class EmbedKeyError(RuntimeError):
    """VOICE_EMBED_KEY is missing or not 32 bytes of base64."""


def _key(settings: Settings) -> bytes:
    raw = settings.voice_embed_key.get_secret_value() if settings.voice_embed_key else ""
    if not raw:
        raise EmbedKeyError("VOICE_EMBED_KEY is not set")
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise EmbedKeyError("VOICE_EMBED_KEY must be base64") from exc
    if len(key) != 32:
        raise EmbedKeyError("VOICE_EMBED_KEY must be 32 bytes (AES-256)")
    if settings.voiceprint_key and raw == settings.voiceprint_key.get_secret_value():
        raise EmbedKeyError("VOICE_EMBED_KEY must not be the voiceprint key")
    return key


def enabled(settings: Settings) -> bool:
    try:
        _key(settings)
    except EmbedKeyError:
        return False
    return True


def _aad(job_id: uuid.UUID, name: str) -> bytes:
    return f"voice-embed:{job_id}:{name}".encode()


def seal(data: bytes, job_id: uuid.UUID, name: str, settings: Settings) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(NONCE)
    return nonce + AESGCM(_key(settings)).encrypt(nonce, data, _aad(job_id, name))


def unseal(blob: bytes, job_id: uuid.UUID, name: str, settings: Settings) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(_key(settings)).decrypt(blob[:NONCE], blob[NONCE:], _aad(job_id, name))


def folder(job_id: uuid.UUID) -> str:
    return f"{PREFIX}/{job_id}/"


def expires_at(job: Job, settings: Settings) -> datetime:
    return job.created_at + timedelta(hours=settings.voice_embed_max_hours)


def expired(job: Job, settings: Settings, now: datetime | None = None) -> bool:
    return (now or datetime.now(UTC)) >= expires_at(job, settings)


# --- queueing --------------------------------------------------------------------------------


def enqueue(
    db: Session,
    *,
    purpose: str,
    organization_id: uuid.UUID,
    conversation_ids: list[uuid.UUID],
    host: dict[str, Any],
    private: dict[str, Any],
    queue: JobQueue,
) -> uuid.UUID:
    """A `voice_embed` job for the host (in `db`'s transaction). `host` is all the host
    ever sees (track ids, clip times, model names); `private` stays in the app (who
    each clip is, which meeting); `conversation_ids` lets a meeting's deletion find
    and purge it."""
    job = Job(
        id=uuid.uuid4(),
        stage=STAGE,
        payload={
            "purpose": purpose,
            "conversation_ids": [str(c) for c in conversation_ids],
            "host": host,
            "private": private,
            "parts": [],
        },
        conversation_id=None,
        organization_id=organization_id,
        max_attempts=1,  # the host's failure is final: the operator queues it again
    )
    db.add(job)
    db.flush()
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="voice_embed_job",
        resource_id=job.id,
        details={
            "purpose": purpose,
            "meetings": len(conversation_ids),
            "clips": sum(len(v) for v in host.get("groups", {}).values()),
            "models": len(host.get("models", [])),
        },
    )
    return job.id


def add_part(
    db: Session, storage: Storage, settings: Settings, job: Job, data: bytes
) -> tuple[str, int]:
    """Seal and store one posted part (the job row is locked by the caller)."""
    name = f"{len(job.payload.get('parts') or [])}-{uuid.uuid4().hex[:8]}.bin"
    blob = seal(data, job.id, name, settings)
    storage.save(folder(job.id) + name, blob)
    job.payload = {**job.payload, "parts": [*(job.payload.get("parts") or []), name]}
    return name, len(blob)


def finish(db: Session, queue: JobQueue, job: Job) -> uuid.UUID:
    """The host is done: the scoring stage takes over (same transaction)."""
    job.transition(JobStatus.SUCCEEDED)
    job.finished_at = datetime.now(UTC)
    job.lease_token = job.lease_expires_at = None
    score = Job(
        id=uuid.uuid4(),
        stage=SCORE_STAGE,
        payload={
            "embed_job_id": str(job.id),
            "purpose": job.payload.get("purpose"),
            "conversation_ids": list(job.payload.get("conversation_ids") or []),
        },
        conversation_id=None,
        organization_id=job.organization_id,
        max_attempts=1,
    )
    db.add(score)
    job.payload = {**job.payload, "score_job_id": str(score.id)}
    db.flush()
    return score.id


def read_parts(
    db: Session, storage: Storage, settings: Settings, embed_job_id: uuid.UUID
) -> tuple[Job, list[bytes]]:
    """Every part of the job, unsealed, then DELETED at once (before any scoring)."""
    job = db.get(Job, embed_job_id, with_for_update=True)
    if job is None or job.stage != STAGE:
        raise LookupError("no such voice_embed job")
    if expired(job, settings):
        purge(db, storage, job, "expired")
        raise TimeoutError("the embeddings expired before they were scored")
    out = []
    try:
        for name in job.payload.get("parts") or []:
            with storage.open(folder(job.id) + name) as f:
                out.append(unseal(f.read(), job.id, name, settings))
    finally:
        purge(db, storage, job, "scored")
    return job, out


# --- deletion --------------------------------------------------------------------------------


def purge(db: Session, storage: Storage, job: Job, reason: str) -> int:
    """Delete the job's embeddings (idempotent); counted in the log, never shown."""
    removed = storage.delete_prefix(folder(job.id))
    if not job.payload.get("purged"):
        job.payload = {**job.payload, "purged": reason}
    if removed:
        logger.info("voice embeddings deleted: %s parts (%s)", removed, reason)
    return removed


def _done(db: Session, job: Job) -> str | None:
    """Why the job's embeddings must go now, or None while they are still needed."""
    if job.status in (JobStatus.FAILED, JobStatus.CANCELLED):
        return job.status.value
    if job.status == JobStatus.SUCCEEDED:
        sid = job.payload.get("score_job_id")
        score = db.get(Job, uuid.UUID(sid)) if sid else None
        if score is None or score.status not in OPEN:
            return "scoring finished"
    return None


def purge_stale(db: Session, storage: Storage, settings: Settings) -> int:
    """Every minute (worker) and at every start: delete what failed, was cancelled,
    was scored, or is older than VOICE_EMBED_MAX_HOURS; expired jobs stop."""
    now = datetime.now(UTC)
    removed = 0
    jobs = db.scalars(
        select(Job).where(Job.stage == STAGE, Job.payload["purged"].astext.is_(None))
    ).all()
    for job in jobs:
        why = "expired" if expired(job, settings, now) else _done(db, job)
        if why is None:
            continue
        if why == "expired":
            _stop(db, job, "expired")
        removed += purge(db, storage, job, why)
    return removed


def _stop(db: Session, job: Job, why: str) -> None:
    for j in [job, *_score_jobs(db, job)]:
        if j.status in OPEN:
            j.transition(JobStatus.FAILED if j.status == JobStatus.RUNNING else JobStatus.CANCELLED)
            j.last_error = f"voice embeddings {why}"
            j.finished_at = datetime.now(UTC)
            j.lease_token = j.lease_expires_at = None


def _score_jobs(db: Session, job: Job) -> list[Job]:
    sid = job.payload.get("score_job_id")
    score = db.get(Job, uuid.UUID(sid)) if sid else None
    return [score] if score is not None else []


def on_startup(db: Session, storage: Storage) -> int:
    """At every start of the app: no embeddings survive a restart. Unfinished voice
    jobs are stopped (the host hears it at its next heartbeat) and every folder goes."""
    removed = 0
    for job in db.scalars(select(Job).where(Job.stage == STAGE)).all():
        if job.payload.get("purged") and job.status not in OPEN:
            continue
        _stop(db, job, "deleted at start-up")
        removed += purge(db, storage, job, "start-up")
    for score in db.scalars(
        select(Job).where(Job.stage == SCORE_STAGE, Job.status.in_(OPEN))
    ).all():
        _stop(db, score, "deleted at start-up")
    record(
        db,
        actor_id=None,
        action=AuditAction.DELETE,
        resource_type="voice_embeddings",
        details={"event": "start-up", "parts": removed},
    )
    return removed


def jobs_of_meeting(db: Session, conversation_id: uuid.UUID) -> list[Job]:
    """Voice embed jobs that hold (or will hold) speech of this meeting."""
    return list(
        db.scalars(
            select(Job).where(
                Job.stage == STAGE,
                Job.payload["conversation_ids"].contains([str(conversation_id)]),
            )
        ).all()
    )


def stop_for_meeting(db: Session, conversation_id: uuid.UUID) -> list[str]:
    """A meeting is being deleted: its voice jobs stop (in the deletion's
    transaction); returns the folders to delete once that commits."""
    folders = []
    for job in jobs_of_meeting(db, conversation_id):
        _stop(db, job, "deleted with a meeting")
        if not job.payload.get("purged"):
            job.payload = {**job.payload, "purged": "meeting deleted"}
        folders.append(folder(job.id))
    return folders
