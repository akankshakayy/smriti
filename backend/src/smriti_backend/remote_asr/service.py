"""Remote transcription by the Indic worker (provider `indic_worker`).

Flow: the app's `transcribe` stage, when `indic_worker` comes first in its chain and
the worker of the meeting's organization is alive, queues a `transcribe_indic` job
(REMOTE_STAGE) instead of transcribing; the app's own worker never claims those.
The Indic worker claims it over HTTPS (`remote_asr.api`), downloads the tracks,
diarizes, transcribes each speaker turn and sends back segments, turns and one
embedding per speaker. The app compares the embeddings with the meeting's enrolled
attendees at once (`speaker_id.matching`) and keeps only the scores; the result
(without embeddings) goes to Storage and an `ingest_transcription` job writes the
raw version, after which the usual stages run (diarize reuses the worker's turns).

If the worker is down (not seen for INDIC_WORKER_ALIVE_SECONDS), `transcribe` uses
the next provider at once (fallback_reason `worker_down`); a remote job left waiting
for longer than INDIC_WORKER_FALLBACK_AFTER_SECONDS, or one the worker gave up on, is
handed to the fallback providers the same way (`hand_over_stale`).

The Indic-Transcribe licence allows self-hosting for Eko's own use only, so a token
is bound to one organization, and only that organization's jobs reach it.
"""

import hashlib
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.orgs.config import operator
from smriti_backend.remote_asr.models import SCOPE_TRANSCRIPTION, ServiceToken
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)

PROVIDER = "indic_worker"
REMOTE_STAGE = "transcribe_indic"
# The speech-enhancement trial on one meeting (10.21): numbers only, never ingested.
EVAL_STAGE = "transcribe_indic_eval"
# IndicXlit candidates for the Roman view (10.29): words in, candidates out.
TRANSLIT_STAGE = "transliterate"
# Another diarizer's speakers on the host (10.58, `speaker_versions`): a new speaker
# version next to the current one.
DIARIZE_STAGE = "diarize_candidate"
# The same, separated as live meetings are today (10.72).
LIVE_SEPARATION_STAGE = "separate_live"
# ... or as uploads and Re-identify are (10.73).
BATCH_SEPARATION_STAGE = "separate_batch"
DIARIZE_STAGES = (DIARIZE_STAGE, LIVE_SEPARATION_STAGE, BATCH_SEPARATION_STAGE)
REMOTE_STAGES = (REMOTE_STAGE, EVAL_STAGE, TRANSLIT_STAGE, *DIARIZE_STAGES)
INGEST_STAGE = "ingest_transcription"
TOKEN_NAME = "indic-worker"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def bootstrap_token(
    db: Session, token: str | None, name: str = TOKEN_NAME, scope: str = SCOPE_TRANSCRIPTION
) -> str:
    """Make sure the INDIC_WORKER_TOKEN secret is a service token of the operator
    organization (once, audited). A token someone revoked stays revoked: a new secret
    is needed. Returns what happened (for the log; never the token)."""
    if not token:
        return "not configured"
    digest = token_hash(token)
    existing = db.scalar(select(ServiceToken).where(ServiceToken.token_sha256 == digest))
    if existing is not None:
        return "revoked" if existing.revoked_at else "present"
    org = operator(db)
    row = ServiceToken(
        name=name,
        scope=scope,
        token_sha256=digest,
        organization_id=org.id,
    )
    db.add(row)
    db.flush()
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="service_token",
        resource_id=row.id,
        details={"name": name, "scope": scope, "source": "secret"},
    )
    return "created"


def find_token(db: Session, token: str) -> ServiceToken | None:
    """The active token with this value, or None."""
    row = db.scalar(select(ServiceToken).where(ServiceToken.token_sha256 == token_hash(token)))
    if row is None or row.revoked_at is not None:
        return None
    return row


def worker_alive(db: Session, organization_id: uuid.UUID | None, settings: Settings) -> bool:
    """A worker of this organization called in within INDIC_WORKER_ALIVE_SECONDS."""
    if organization_id is None:
        return False
    since = datetime.now(UTC) - timedelta(seconds=settings.indic_worker_alive_seconds)
    return (
        db.scalar(
            select(func.count())
            .select_from(ServiceToken)
            .where(
                ServiceToken.organization_id == organization_id,
                ServiceToken.scope == SCOPE_TRANSCRIPTION,
                ServiceToken.revoked_at.is_(None),
                ServiceToken.last_seen_at >= since,
            )
        )
        or 0
    ) > 0


def queue_remote(
    db: Session,
    queue: JobQueue,
    conversation_id: uuid.UUID,
    replaces: uuid.UUID | None,
    fallbacks: list[str],
    settings: Settings,
    parts: list[int] | None = None,
    base: uuid.UUID | None = None,
    live: bool = False,
    run_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """The remote job for the Indic worker (in the caller's transaction). `parts`: the
    recording parts to transcribe (plan 10.22; default the first), `base`: the raw
    version whose lines are kept for the parts before, `live`: transcribed while it is
    recorded (10.23)."""
    return queue.enqueue(
        REMOTE_STAGE,
        {
            "conversation_id": str(conversation_id),
            "replaces": str(replaces) if replaces else None,
            "fallbacks": fallbacks,
            "parts": parts or [0],
            "base": str(base) if base else None,
            **({"live": True} if live else {}),
            # Run again (10.62): the version it makes is that run's.
            **({"run_id": str(run_id)} if run_id else {}),
        },
        max_attempts=settings.indic_worker_max_attempts,
        session=db,
    )


def _recording_open(db: Session, job: Job) -> bool:
    from smriti_backend.conversations.models import Conversation

    meeting = db.get(Conversation, uuid.UUID(job.payload["conversation_id"]))
    if meeting is None:
        return False
    return meeting.recording_completed_at is None and meeting.recording_parts - 1 in job_parts(
        job.payload
    )


def hand_over(
    db: Session,
    queue: JobQueue,
    job: Job,
    reason: str,
    *,
    cancel: bool = True,
    fallback: bool = True,
) -> uuid.UUID | None:
    """Give a remote job's meeting to its fallback providers (a new `transcribe` job
    recording why). With `cancel`, the remote job itself becomes cancelled (it is not
    a failure of the meeting). None when there is no fallback."""
    fallbacks = [p for p in job.payload.get("fallbacks") or [] if p != PROVIDER]
    if cancel and job.status in (JobStatus.PENDING, JobStatus.RUNNING):
        job.transition(JobStatus.CANCELLED)
        job.finished_at = datetime.now(UTC)
        job.lease_token = job.lease_expires_at = None
        job.last_error = f"handed to {', '.join(fallbacks) or 'nobody'}: {reason}"
    if not fallbacks or not fallback:
        return None
    new_id = queue.enqueue(
        "transcribe",
        {
            "conversation_id": job.payload["conversation_id"],
            "replaces": job.payload.get("replaces"),
            "providers": fallbacks,
            "prior_attempts": [{"provider": PROVIDER, "outcome": "unavailable", "reason": reason}],
        },
        session=db,
    )
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="job",
        resource_id=new_id,
        details={
            "conversation_id": job.payload["conversation_id"],
            "stage": "transcribe",
            "fallback_for": str(job.id),
            "reason": reason,
            "providers": fallbacks,
        },
    )
    notify_admins(
        db,
        "asr_fallback",
        {
            "conversation_id": job.payload["conversation_id"],
            "from": PROVIDER,
            "to": fallbacks[0],
            "reason": reason,
        },
        conversation_id=uuid.UUID(job.payload["conversation_id"]),
    )
    return new_id


def hand_over_stale(db: Session, queue: JobQueue, settings: Settings) -> int:
    """Remote jobs still waiting after INDIC_WORKER_FALLBACK_AFTER_SECONDS while no
    worker of their organization is alive go to the fallback providers. Called by the
    app's worker loop. Returns how many were handed over."""
    since = datetime.now(UTC) - timedelta(seconds=settings.indic_worker_fallback_after_seconds)
    waiting = db.scalars(
        select(Job)
        .where(
            Job.stage == REMOTE_STAGE,
            Job.status == JobStatus.PENDING,
            Job.created_at < since,
        )
        .with_for_update(skip_locked=True)
    ).all()
    handed = 0
    for job in waiting:
        if worker_alive(db, job.organization_id, settings):
            continue
        if job.payload.get("live") and _recording_open(db, job):
            # Live transcription (10.23) of a meeting still being recorded: dropped;
            # its `transcribe` job at the end runs as usual.
            hand_over(db, queue, job, "worker_down", fallback=False)
            continue
        if settings.asr_fallback_mode == "wait":
            # 10.61: no silent fallback. The meeting waits for the worker; a person
            # may choose another model now on its page.
            continue
        hand_over(db, queue, job, "worker_down")
        handed += 1
    # The hard time limit applies to remote jobs too: the worker hears it at its next
    # heartbeat and stops.
    limit = settings.stage_max_seconds(REMOTE_STAGE)
    for job in db.scalars(
        select(Job)
        .where(
            Job.stage == REMOTE_STAGE,
            Job.status == JobStatus.RUNNING,
            Job.started_at < datetime.now(UTC) - timedelta(seconds=limit),
        )
        .with_for_update(skip_locked=True)
    ):
        job.transition(JobStatus.FAILED)
        job.finished_at = datetime.now(UTC)
        job.lease_token = job.lease_expires_at = None
        job.last_error = f"StageTimeLimitError: stopped after its time limit of {limit:.0f} s"
        logger.error("remote job %s: past its time limit; failed", job.id)
    if handed:
        logger.warning("handed %d remote transcription job(s) to fallbacks: worker down", handed)
    return handed


def result_key(conversation_id: uuid.UUID | str, job_id: uuid.UUID) -> str:
    return f"conversations/{conversation_id}/remote/{job_id}.json"


def strip_embeddings(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tracks as stored: everything but the speaker embeddings (never stored)."""
    out = []
    for t in tracks:
        t = dict(t)
        t["speakers"] = [
            {k: v for k, v in sp.items() if k != "embedding"} for sp in t.get("speakers") or []
        ]
        out.append(t)
    return out


def job_parts(payload: dict) -> list[int]:
    """The recording parts a remote job transcribes (jobs from before 10.22: the first)."""
    return [int(p) for p in payload.get("parts") or [0]]
