"""One-time operations requested by the operator at deployment (no shell reaches the
containers). OPS_RETRANSCRIBE is a JSON request:

    {"title": "<exact meeting title>", "owner": "<owner's display name or username>",
     "providers": ["indic_worker"]}

The one meeting with exactly that title whose owner has that name (case ignored) has
its pending and running stages cancelled and gets a new `transcribe` job with those
providers (a new raw version next to any existing one); the usual stages follow.
Nothing happens unless exactly one meeting matches.

    {"fallbacks": true, "providers": ["indic_worker"], "since": "2026-12-17T00:00:00+05:30"}

re-transcribes, the same way, every meeting whose newest transcript came from another
model because the preferred one was unavailable (`ops.asr_fallbacks`, 10.61), but
only those nobody has edited and that have no action points yet: a new version must
never hide a person's corrections or duplicate tracked action points. The others are
listed as skipped (10.62's Run again handles them). Done once per request (an audit
entry holds the request's hash); the log shows the number of matches and the
meeting's id only, never its title or content.
"""

import hashlib
import json
import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation, Transcript, TranscriptKind
from smriti_backend.jobs import JobQueue
from smriti_backend.pipeline.cancel import cancel_pipeline
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)
RESOURCE = "ops_retranscribe"


def _request(raw: str) -> tuple[dict[str, Any], str]:
    data = json.loads(raw)
    if not isinstance(data, dict) or not (
        data.get("fallbacks") is True or (data.get("title") and data.get("owner"))
    ):
        raise ValueError("OPS_RETRANSCRIBE needs title and owner, or fallbacks: true")
    providers = data.get("providers") or []
    if not isinstance(providers, list) or not all(isinstance(p, str) for p in providers):
        raise ValueError("providers must be a list of names")
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return data, digest


def matches(db: Session, title: str, owner: str) -> list[uuid.UUID]:
    name = owner.strip().lower()
    return list(
        db.scalars(
            select(Conversation.id)
            .join(User, User.id == Conversation.owner_id)
            .where(
                Conversation.title == title,
                or_(
                    func.lower(func.coalesce(User.display_name, "")) == name,
                    func.lower(User.username) == name,
                ),
            )
        )
    )


def ops_retranscribe(sessions: sessionmaker[Session], queue: JobQueue, settings: Settings) -> str:
    """Runs OPS_RETRANSCRIBE once; returns what happened (for the log)."""
    if not settings.ops_retranscribe:
        return "not requested"
    data, digest = _request(settings.ops_retranscribe)
    for p in data.get("providers") or []:
        if p not in settings.asr_selectable:
            return f"refused: provider {p!r} is not available"
    with sessions.begin() as db:
        done = db.scalar(
            select(AuditLog.id).where(
                AuditLog.resource_type == RESOURCE,
                cast(AuditLog.details["request"].astext, String) == digest,
            )
        )
        if done is not None:
            return "already done"
        if data.get("fallbacks") is True:
            return _rerun_fallbacks(db, queue, data, digest)
        found = matches(db, str(data["title"]), str(data["owner"]))
        if len(found) != 1:
            return f"{len(found)} matching meeting(s): nothing done (exactly one is needed)"
        cid = found[0]
        cancelled = cancel_pipeline(db, cid, None)
        raw = db.scalar(
            select(Transcript.id)
            .where(Transcript.conversation_id == cid, Transcript.kind == TranscriptKind.RAW_ASR)
            .order_by(Transcript.created_at.desc(), Transcript.id)
            .limit(1)
        )
        payload: dict[str, Any] = {
            "conversation_id": str(cid),
            "replaces": str(raw) if raw else None,
        }
        if data.get("providers"):
            payload["providers"] = data["providers"]
        job_id = queue.enqueue("transcribe", payload, session=db)
        record(
            db,
            actor_id=None,
            action=AuditAction.EDIT,
            resource_type=RESOURCE,
            resource_id=cid,
            details={
                "request": digest,
                "cancelled": [
                    {"job_id": str(c.job_id), "stage": c.stage, "was": c.was} for c in cancelled
                ],
                "job_id": str(job_id),
                "providers": data.get("providers"),
                "replaces": payload["replaces"],
            },
        )
        return (
            f"1 matching meeting ({cid}): {len(cancelled)} job(s) cancelled, "
            f"transcription queued ({job_id})"
        )


def _queue_again(
    db: Session, queue: JobQueue, cid: uuid.UUID, providers: list[str] | None
) -> tuple[uuid.UUID, list[Any], uuid.UUID | None]:
    cancelled = cancel_pipeline(db, cid, None)
    raw = db.scalar(
        select(Transcript.id)
        .where(Transcript.conversation_id == cid, Transcript.kind == TranscriptKind.RAW_ASR)
        .order_by(Transcript.created_at.desc(), Transcript.id)
        .limit(1)
    )
    payload: dict[str, Any] = {"conversation_id": str(cid), "replaces": str(raw) if raw else None}
    if providers:
        payload["providers"] = providers
    return queue.enqueue("transcribe", payload, session=db), cancelled, raw


def _rerun_fallbacks(db: Session, queue: JobQueue, data: dict[str, Any], digest: str) -> str:
    from smriti_backend.ops.asr_fallbacks import fallback_meetings

    since = datetime.fromisoformat(data["since"]) if data.get("since") else None
    rows = fallback_meetings(db, since=since)
    queued, skipped = [], []
    for row in rows:
        cid = uuid.UUID(row["conversation_id"])
        if row["edited"] or row["action_points"]:
            skipped.append(str(cid))
            continue
        job_id, cancelled, raw = _queue_again(db, queue, cid, data.get("providers"))
        queued.append(str(cid))
        record(
            db,
            actor_id=None,
            action=AuditAction.EDIT,
            resource_type=RESOURCE,
            resource_id=cid,
            details={
                "request": digest,
                "fallback_rerun": True,
                "cancelled": len(cancelled),
                "job_id": str(job_id),
                "providers": data.get("providers"),
                "replaces": str(raw) if raw else None,
            },
        )
    if not queued:
        # Still mark the request done, so it is not looked at again at every start.
        record(
            db,
            actor_id=None,
            action=AuditAction.EDIT,
            resource_type=RESOURCE,
            details={"request": digest, "fallback_rerun": True, "queued": 0},
        )
    return json.dumps({"fallback_meetings": len(rows), "queued": queued, "skipped": skipped})


STAGES_RESOURCE = "ops_run_stages"


def ops_run_stages(sessions: sessionmaker[Session], queue: JobQueue, settings: Settings) -> str:
    """OPS_RUN_STAGES: {"conversation_id": "<id>", "stages": ["summarize"]}. Each named
    stage whose newest job failed or was cancelled is queued again (the later stages
    follow by themselves). Once per request (audited); ids and counts only."""
    from smriti_backend.jobs import Job, JobStatus
    from smriti_backend.pipeline.status import STAGES, stage_of

    if not settings.ops_run_stages:
        return "not requested"
    data = json.loads(settings.ops_run_stages)
    # Pipeline stages, plus measure_levels and the enhancement trial (10.21).
    stages = [
        s
        for s in data.get("stages") or []
        if (s in STAGES and s != "transcribe")
        or s in ("measure_levels", "enhancement_eval", "llm_compare", "prompt_compare")
    ]
    cid = uuid.UUID(str(data["conversation_id"]))
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    with sessions.begin() as db:
        if db.scalar(
            select(AuditLog.id).where(
                AuditLog.resource_type == STAGES_RESOURCE,
                cast(AuditLog.details["request"].astext, String) == digest,
            )
        ):
            return "already done"
        if db.get(Conversation, cid) is None:
            return "no such meeting: nothing done"
        newest: dict[str, Job] = {}
        for job in db.scalars(
            select(Job).where(Job.conversation_id == cid).order_by(Job.created_at.desc())
        ):
            newest.setdefault(stage_of(job.stage), job)
        queued = []
        for stage in stages:
            last = newest.get(stage)
            if last is not None and last.status in (JobStatus.FAILED, JobStatus.CANCELLED):
                queued.append(str(queue.enqueue(last.stage, dict(last.payload), session=db)))
            elif stage == "enhancement_eval":
                payload = {"conversation_id": str(cid)}
                queued.append(str(queue.enqueue("transcribe_indic_eval", payload, session=db)))
            elif stage in ("llm_compare", "prompt_compare") or (
                last is None and stage == "measure_levels"
            ):
                # llm_compare: Claude vs the on-prem LLM (10.24), numbers only.
                payload = {"conversation_id": str(cid)}
                queued.append(str(queue.enqueue(stage, payload, session=db)))
        record(
            db,
            actor_id=None,
            action=AuditAction.CREATE,
            resource_type=STAGES_RESOURCE,
            resource_id=cid,
            details={"request": digest, "stages": stages, "jobs": queued},
        )
        return f"{len(queued)} of {len(stages)} stage(s) queued for {cid}"
