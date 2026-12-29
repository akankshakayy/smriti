"""Every Score now / Learn voices run of a meeting's answer key and what became of it
(plan 10.71): waiting, running (since when, doing what), done, or failed with the reason
in plain words. Codes, times and numbers only; error messages stay in the job row."""

import re
import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.jobs import Job, JobStatus

SCORE, LEARN, CHECK = "key_eval", "learn_from_key", "voiceprint_check"
KINDS: dict[str, Literal["score", "learn", "check"]] = {
    SCORE: "score",
    LEARN: "learn",
    CHECK: "check",
}
ACTIVE = (JobStatus.PENDING, JobStatus.RUNNING)

REASONS = (
    ("StageTimeLimitError", "It took longer than allowed and was stopped."),
    ("lease expired", "The server restarted while it was running."),
    ("DiarizationModelMissingError", "The voice model is missing on the server."),
    ("VoiceprintsDisabled", "Voiceprints are turned off on the server."),
    ("StorageNotFound", "The meeting's audio could not be read."),
    ("FileNotFoundError", "The meeting's audio could not be read."),
    ("InvalidDataError", "The meeting's audio could not be read."),
    ("MemoryError", "The server ran out of memory."),
    ("exit code", "The server stopped it, most likely because it ran out of memory."),
    ("OperationalError", "The database could not be reached."),
)
_ERROR_TYPE = re.compile(r"^(?:[\w.]+\.)?(\w+(?:Error|Exception|Exceeded))\b", re.M)


class RunOut(BaseModel):
    id: uuid.UUID
    kind: Literal["score", "learn", "check"]
    state: Literal["waiting", "running", "done", "failed", "cancelled"]
    key_number: int | None
    # Started by Smriti itself (a new speaker version, or after learning).
    automatic: bool
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_seconds: float | None
    step: str | None
    done: int | None
    total: int | None
    attempt: int
    reason: str | None


def plain_reason(error: str | None) -> str:
    text = error or ""
    for mark, words in REASONS:
        if mark in text:
            return words
    found = _ERROR_TYPE.findall(text)
    return f"Something went wrong on the server ({found[-1] if found else 'unknown error'})."


def _state(job: Job) -> Literal["waiting", "running", "done", "failed", "cancelled"]:
    return {
        JobStatus.PENDING: "waiting",
        JobStatus.RUNNING: "running",
        JobStatus.SUCCEEDED: "done",
        JobStatus.FAILED: "failed",
        JobStatus.CANCELLED: "cancelled",
    }[job.status]  # type: ignore[return-value]


def run_of(job: Job) -> RunOut:
    state = _state(job)
    progress = (job.progress or {}) if state == "running" else {}
    end = job.finished_at or (datetime.now(UTC) if state == "running" else None)
    return RunOut(
        id=job.id,
        kind=KINDS[job.stage],
        state=state,
        key_number=job.payload.get("key_number"),
        automatic=not job.payload.get("requested_by"),
        queued_at=job.created_at,
        started_at=job.first_started_at or job.started_at,
        finished_at=job.finished_at,
        duration_seconds=(
            round((end - job.started_at).total_seconds(), 1) if end and job.started_at else None
        ),
        step=progress.get("step"),
        done=progress.get("done"),
        total=progress.get("total"),
        attempt=max(1, job.attempts),
        reason=plain_reason(job.last_error) if state == "failed" else None,
    )


def recent(db: Session, conversation_id: uuid.UUID, limit: int = 10) -> list[RunOut]:
    """Newest first, the ones still going on top."""
    jobs = db.scalars(
        select(Job)
        .where(Job.conversation_id == conversation_id, Job.stage.in_(KINDS))
        .order_by(Job.status.in_(ACTIVE).desc(), Job.created_at.desc())
        .limit(limit)
    ).all()
    return [run_of(j) for j in jobs]


def busy(db: Session, conversation_id: uuid.UUID) -> bool:
    return (
        db.scalar(
            select(Job.id)
            .where(
                Job.conversation_id == conversation_id,
                Job.stage.in_(KINDS),
                Job.status.in_(ACTIVE),
            )
            .limit(1)
        )
        is not None
    )
