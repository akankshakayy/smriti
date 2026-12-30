"""Where a conversation is in the processing pipeline, from its jobs.

Each stage's state is its newest job (a retry or a re-transcription adds a new
job; older ones are history). The pipeline as a whole is:

- `awaiting_audio`: the recording is not complete yet;
- `running`: some stage has a job waiting, running or scheduled for a retry;
- `failed`: nothing is running and some stage's newest job failed;
- `cancelled`: nothing is running and some stage's newest job was cancelled (what
  was done before is kept; the stage can be queued again);
- `succeeded`: every stage's newest job succeeded;
- `idle`: none of the above (e.g. recorded before jobs were tracked).

Callers poll while it is `running` and stop otherwise.
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import Job, JobStatus
from smriti_backend.jobs.queue import WAITING_PREFIX

# In pipeline order.
STAGES = (
    "transcribe",
    "diarize",
    "screen",
    "summarize",
    "evaluate_summary",
    "extract_actions",
    "follow_up",
    "index",
)
# Jobs that are part of a stage: the Indic worker's remote job and the ingest of its
# result are the `transcribe` stage (the newest of them is the stage's state).
STAGE_OF = {
    "transcribe_indic": "transcribe",
    "ingest_transcription": "transcribe",
    "identify_speakers": "diarize",
}
JOB_STAGES = (*STAGES, *STAGE_OF)
MAX_ERROR_CHARS = 500


def stage_of(job_stage: str) -> str:
    return STAGE_OF.get(job_stage, job_stage)


class StageState(StrEnum):
    NOT_STARTED = "not_started"
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PipelineState(StrEnum):
    AWAITING_AUDIO = "awaiting_audio"
    RUNNING = "running"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SUCCEEDED = "succeeded"
    IDLE = "idle"


@dataclass(frozen=True)
class StageStatus:
    stage: str
    state: StageState
    job_id: uuid.UUID | None = None
    # The job that stands for the stage (e.g. transcribe_indic for transcribe).
    job_stage: str | None = None
    attempts: int = 0
    max_attempts: int | None = None
    # The last attempt's error: why it failed, or why it is being retried.
    error: str | None = None
    # Why, as a code with plain words in the app (`pipeline.failures.REASONS`).
    reason: str | None = None
    # When a retry after an error is due (pending after a failed attempt).
    next_attempt_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    # Waiting for something outside Smriti before it runs again (plan 10.19):
    # "ai_usage_limit" until `waiting_until`.
    waiting_for: str | None = None
    waiting_until: datetime | None = None


def error_summary(error: str | None) -> str | None:
    """The useful part of a stored error: the last line of a traceback (exception
    type and message), shortened. The full text stays in the jobs table."""
    if not error:
        return None
    lines = [line.strip() for line in error.strip().splitlines() if line.strip()]
    last = lines[-1] if lines else error.strip()
    return last if len(last) <= MAX_ERROR_CHARS else last[: MAX_ERROR_CHARS - 1] + "…"


def stage_status(stage: str, job: Job | None) -> StageStatus:
    from smriti_backend.pipeline.failures import reason_of

    if job is None:
        return StageStatus(stage, StageState.NOT_STARTED)
    waiting = job.status == JobStatus.PENDING and (job.last_error or "").startswith(WAITING_PREFIX)
    retrying = job.status == JobStatus.PENDING and job.attempts > 0 and not waiting
    return StageStatus(
        stage=stage,
        state=StageState(job.status.value),
        job_id=job.id,
        job_stage=job.stage,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        error=error_summary(job.last_error) if job.status == JobStatus.FAILED or retrying else None,
        reason=reason_of(job.last_error) if job.status == JobStatus.FAILED else None,
        next_attempt_at=job.run_after if retrying else None,
        started_at=job.started_at,
        finished_at=job.finished_at,
        waiting_for="ai_usage_limit" if waiting else None,
        waiting_until=job.run_after if waiting else None,
    )


def latest_jobs(
    db: Session,
    user: User,
    conversation_id: uuid.UUID,
    level: AccessLevel = AccessLevel.VIEWER,
) -> dict[str, Job]:
    """The newest job of each pipeline stage, through the access check (rule 4)."""
    stmt = (
        select(Job)
        .where(
            Job.conversation_id == conversation_id,
            Job.stage.in_(JOB_STAGES),
            # Run again jobs (10.62) belong to a version not chosen yet: shown with the
            # versions, not as the meeting's own processing.
            ~Job.payload.has_key("run_id"),
        )
        .order_by(Job.created_at.desc(), Job.id)
    )
    stmt = restrict_to_accessible(stmt, user, Job.conversation_id, level)
    newest: dict[str, Job] = {}
    for job in db.scalars(stmt):
        if job.stage == "identify_speakers":
            continue  # part of diarize, but never what diarize's state is
        newest.setdefault(stage_of(job.stage), job)
    return newest


def pipeline_state(recording_complete: bool, stages: list[StageStatus]) -> PipelineState:
    states = {s.state for s in stages}
    if not recording_complete:
        return PipelineState.AWAITING_AUDIO
    if states & {StageState.PENDING, StageState.RUNNING}:
        return PipelineState.RUNNING
    if StageState.FAILED in states:
        return PipelineState.FAILED
    if StageState.CANCELLED in states:
        return PipelineState.CANCELLED
    if states == {StageState.SUCCEEDED}:
        return PipelineState.SUCCEEDED
    return PipelineState.IDLE


def pipeline_states(
    db: Session, user: User, conversations: Sequence[Conversation]
) -> dict[uuid.UUID, PipelineState]:
    """The pipeline state of many conversations in one query (for lists)."""
    ids = [c.id for c in conversations]
    if not ids:
        return {}
    stmt = (
        select(Job)
        .where(
            Job.conversation_id.in_(ids),
            Job.stage.in_(JOB_STAGES),
            ~Job.payload.has_key("run_id"),
        )
        .ext(distinct_on(Job.conversation_id, Job.stage))
        .order_by(Job.conversation_id, Job.stage, Job.created_at.desc(), Job.id)
    )
    newest: dict[uuid.UUID, dict[str, Job]] = defaultdict(dict)
    for job in db.scalars(restrict_to_accessible(stmt, user, Job.conversation_id)):
        if job.conversation_id is None or job.stage == "identify_speakers":
            continue
        stage = stage_of(job.stage)
        held = newest[job.conversation_id].get(stage)
        if held is None or (job.created_at, str(job.id)) > (held.created_at, str(held.id)):
            newest[job.conversation_id][stage] = job
    return {
        c.id: pipeline_state(
            c.recording_completed_at is not None,
            [stage_status(stage, newest[c.id].get(stage)) for stage in STAGES],
        )
        for c in conversations
    }


def processed_at(
    db: Session, user: User, conversations: Sequence[Conversation]
) -> dict[uuid.UUID, datetime | None]:
    """When each meeting's processing last finished a stage successfully (the
    freshness badge, plan 14.5): None if nothing has finished yet."""
    ids = [c.id for c in conversations]
    if not ids:
        return {}
    stmt = (
        select(Job.conversation_id, func.max(Job.finished_at))
        .where(
            Job.conversation_id.in_(ids),
            Job.stage.in_(STAGES),
            Job.status == JobStatus.SUCCEEDED,
        )
        .group_by(Job.conversation_id)
    )
    found = dict(db.execute(restrict_to_accessible(stmt, user, Job.conversation_id)).all())
    return {i: found.get(i) for i in ids}
