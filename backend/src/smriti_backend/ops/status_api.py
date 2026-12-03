"""The admins' status page (plan 17.3): is the deployment healthy right now?

    GET /admin/status     (admins only, audited)

Health checks (database, storage), the worker (jobs waiting, running, failed and
finished in the last 24 hours, the newest finished job, the oldest waiting one),
the latest backup and its restore test, free disk, which providers run and the
release. Counts and times only: no meeting content.
"""

import os
import shutil
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.asr_usage import usage as sarvam_usage
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction, AuditLog, AuditOutcome
from smriti_backend.auth.models import User
from smriti_backend.cloud import active_cloud_providers
from smriti_backend.conversations.models import Transcript
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.health import default_checks
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus
from smriti_backend.ops.asr_mix import asr_mix
from smriti_backend.ops.backup import last_backup
from smriti_backend.orgs.scope import OperatorAdmin

router = APIRouter(prefix="/admin", tags=["admin"])


class StatusOut(BaseModel):
    checked_at: datetime
    healthy: bool
    environment: str
    release: str | None
    providers: dict[str, str]
    cloud_providers: list[str]
    cloud_allowed_recordings: int
    checks: dict[str, str]
    jobs: dict[str, Any]
    backup: dict[str, Any] | None
    disk: dict[str, int] | None
    # Speech recognition (plan 4.11): the provider chain, the Sarvam credit meter and
    # how many meetings' current transcript came from a fallback.
    asr: dict[str, Any] = {}
    # Sign-in (plan 3.10): Google on or off, password sign-in on or off, and every
    # use of the emergency admin's password in the last 30 days.
    sign_in: dict[str, Any] = {}


@router.get("/status", response_model=StatusOut)
def status(
    admin: OperatorAdmin, db: DbSession, settings: AppSettings, request: Request
) -> StatusOut:
    checks: dict[str, str] = {}
    for name, check in default_checks().items():
        try:
            check()
            checks[name] = "ok"
        except Exception as exc:
            checks[name] = f"error: {type(exc).__name__}"

    now = datetime.now(UTC)
    day = now - timedelta(days=1)
    by_status = dict(db.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    recent = dict(
        db.execute(
            select(Job.status, func.count()).where(Job.finished_at >= day).group_by(Job.status)
        ).all()
    )
    oldest_pending = db.scalar(
        select(func.min(Job.created_at)).where(Job.status == JobStatus.PENDING)
    )
    jobs = {
        "pending": by_status.get(JobStatus.PENDING, 0),
        "running": by_status.get(JobStatus.RUNNING, 0),
        "succeeded_24h": recent.get(JobStatus.SUCCEEDED, 0),
        "failed_24h": recent.get(JobStatus.FAILED, 0),
        "last_finished_at": db.scalar(select(func.max(Job.finished_at))),
        "oldest_pending_seconds": round((now - oldest_pending).total_seconds())
        if oldest_pending
        else None,
    }

    backup = last_backup(settings)
    if backup is not None:
        test = backup.get("restore_test") or {}
        backup = {
            k: backup.get(k)
            for k in ("started_at", "finished_at", "ok", "dump", "dump_bytes", "storage_copy",
                      "storage_bytes", "error")
        }  # fmt: skip
        backup["restore_test_ok"] = test.get("ok")
        backup["restore_test_seconds"] = test.get("seconds")

    disk = None
    try:
        usage = shutil.disk_usage(settings.storage_dir)
        disk = {"total_bytes": usage.total, "free_bytes": usage.free}
    except OSError:
        pass

    meter = sarvam_usage(db, settings)
    fallbacks = db.scalar(
        select(func.count()).where(
            Transcript.id.in_(current_transcript_ids()), Transcript.fallback_reason.is_not(None)
        )
    )
    asr = {
        "chain": list(settings.asr_chain),
        "sarvam_today_hours": meter.today_hours,
        "sarvam_month_hours": meter.month_hours,
        "sarvam_budget_hours": meter.budget_hours,
        "sarvam_budget_percent": meter.percent,
        "fallback_meetings": fallbacks or 0,
        # Which recognizer the last 14 days' meetings got (10.28).
        "recent": asr_mix(db),
    }

    emergency = db.execute(
        select(AuditLog.occurred_at, User.username, AuditLog.ip_address)
        .join(User, User.id == AuditLog.actor_user_id)
        .where(
            AuditLog.action == AuditAction.LOGIN,
            AuditLog.outcome == AuditOutcome.SUCCESS,
            AuditLog.details["emergency_admin"].as_boolean().is_(True),
            AuditLog.occurred_at >= now - timedelta(days=30),
        )
        .order_by(AuditLog.occurred_at.desc())
        .limit(50)
    ).all()
    sign_in = {
        "google": settings.google_configured,
        "google_domain": settings.google_allowed_domain,
        "password": settings.password_login_on,
        "emergency_admin_configured": bool(settings.break_glass_admin_email),
        "admin_grant_requires_approval": settings.admin_grant_requires_approval,
        "session_max_hours": settings.session_max_hours,
        "emergency_logins": [
            {"at": at, "username": username, "ip": ip} for at, username, ip in emergency
        ],
    }

    healthy = all(v == "ok" for v in checks.values()) and (backup is None or bool(backup["ok"]))
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="system_status",
        details={"healthy": healthy},
        request=request,
    )
    db.commit()
    return StatusOut(
        checked_at=now,
        healthy=healthy,
        environment=settings.environment,
        release=os.environ.get("EKO_RELEASE"),
        providers={
            "llm": settings.llm_provider,
            "asr": ",".join(settings.asr_chain),
            "embeddings": settings.embedding_provider,
        },
        cloud_providers=active_cloud_providers(settings),
        cloud_allowed_recordings=len(settings.cloud_allowed_recordings),
        checks=checks,
        jobs=jobs,
        backup=backup,
        disk=disk,
        asr=asr,
        sign_in=sign_in,
    )
