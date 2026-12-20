"""Run again endpoints (plan 10.62), for the meeting's owner and editors; every call is
audited (ids, models and counts; never text).

    GET  /conversations/{id}/runs/options             models, what it redoes, expected time
    POST /conversations/{id}/runs                     {"kind": "transcribe", "model"} -> 202
    GET  /conversations/{id}/transcript-versions      every version, runs on the way
    GET  /conversations/{id}/transcript-versions/compare?a=&b=
    GET  /conversations/{id}/transcript-versions/{tid}/carry-over
    POST /conversations/{id}/transcript-versions/{tid}/choose   {"carry": [segment ids]}
"""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from smriti_backend.access.dependencies import EditableConversation
from smriti_backend.api.deps import AppJobQueue, AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.conversations.transcription_models import choice, choices
from smriti_backend.runs import service
from smriti_backend.runs.service import RunError

router = APIRouter(tags=["run again"])


def _fail(exc: RunError) -> HTTPException:
    return HTTPException(exc.status, detail=str(exc))


class ModelOptionOut(BaseModel):
    provider: str
    label: str
    available: bool
    default: bool
    reason: str | None
    cloud: bool
    # Expected recognition time for this meeting (seconds), from recent runs; None:
    # not known yet.
    expected_seconds: int | None


class OptionsOut(BaseModel):
    kind: Literal["transcribe"] = "transcribe"
    models: list[ModelOptionOut]
    # What a transcription run redoes, in plain words.
    downstream: list[str]
    audio_seconds: int | None
    # Why a run cannot be asked for now (None: it can).
    blocked: str | None


@router.get("/conversations/{conversation_id}/runs/options", response_model=OptionsOut)
def run_options(
    conversation: EditableConversation, db: DbSession, settings: AppSettings
) -> OptionsOut:
    audio = service.audio_ms(db, conversation.id)
    blocked = None
    if conversation.recording_completed_at is None:
        blocked = "The recording is not complete yet"
    elif service.busy(db, conversation.id, service.TRANSCRIBE_STAGES):
        blocked = "A transcription is already queued or running for this meeting"
    elif service.newest_raw(db, conversation.id) is None:
        blocked = "No transcript yet"
    return OptionsOut(
        models=[
            ModelOptionOut(
                provider=c.provider,
                label=c.label,
                available=c.available,
                default=c.default,
                reason=c.reason,
                cloud=c.cloud,
                expected_seconds=service.expected_seconds(
                    db, conversation.organization_id, c.provider, audio
                ),
            )
            for c in choices(db, conversation, settings)
        ],
        downstream=service.DOWNSTREAM,
        audio_seconds=round(audio / 1000) if audio else None,
        blocked=blocked,
    )


class RunIn(BaseModel):
    kind: Literal["transcribe"] = "transcribe"
    model: str = Field(min_length=1, max_length=80)


class RunOut(BaseModel):
    run_id: uuid.UUID
    job_id: uuid.UUID | None
    model: str
    created_at: datetime | None


@router.post(
    "/conversations/{conversation_id}/runs",
    response_model=RunOut,
    status_code=status.HTTP_202_ACCEPTED,
)
def request_run(
    body: RunIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    settings: AppSettings,
    request: Request,
) -> RunOut:
    """Transcribe the meeting again with the chosen model, as a new version (owner and
    editors). 422: unknown or unavailable model (with the reason); 409: not now; 429:
    over RUN_AGAIN_PER_USER_PER_HOUR."""
    picked = choice(db, conversation, settings, body.model)
    if picked is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="unknown model")
    if not picked.available:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=picked.reason)
    try:
        run = service.request_run(
            db,
            queue,
            conversation,
            user,
            body.model,
            per_hour=settings.run_again_per_user_per_hour,
        )
    except RunError as exc:
        db.rollback()
        record(
            db,
            actor_id=user.id,
            action=AuditAction.CREATE,
            resource_type="pipeline_run",
            resource_id=conversation.id,
            outcome=AuditOutcome.DENIED,
            details={"model": body.model, "reason": str(exc)},
            request=request,
        )
        db.commit()
        raise _fail(exc) from exc
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="pipeline_run",
        resource_id=run.id,
        details={
            "conversation_id": str(conversation.id),
            "kind": run.kind,
            "model": run.model,
            "job_id": str(run.job_id),
            "base_transcript_id": str(run.base_transcript_id),
        },
        request=request,
    )
    db.commit()
    return RunOut(run_id=run.id, job_id=run.job_id, model=run.model, created_at=run.created_at)


class VersionOut(BaseModel):
    raw_id: uuid.UUID
    transcript_id: uuid.UUID
    kind: str
    provider: str | None
    model_label: str
    model: str | None
    created_at: datetime
    fallback_reason: str | None
    lines: int
    speakers: int
    corrections: int
    has_summary: bool
    current: bool
    state: str
    run_id: uuid.UUID | None
    requested_by: str | None
    requested_at: datetime | None


class PendingRunOut(BaseModel):
    run_id: uuid.UUID
    provider: str
    model_label: str
    requested_by: str | None
    requested_at: datetime
    state: str
    error: str | None


class VersionsOut(BaseModel):
    versions: list[VersionOut]
    pending: list[PendingRunOut]


@router.get("/conversations/{conversation_id}/transcript-versions", response_model=VersionsOut)
def transcript_versions(
    conversation: EditableConversation, user: CurrentUser, db: DbSession, request: Request
) -> VersionsOut:
    found = service.list_versions(db, conversation)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="transcript_versions",
        resource_id=conversation.id,
        details={"versions": len(found.versions), "pending": len(found.pending)},
        request=request,
    )
    db.commit()
    return VersionsOut(
        versions=[VersionOut(**v.__dict__) for v in found.versions],
        pending=[PendingRunOut(**p.__dict__) for p in found.pending],
    )


class LineOut(BaseModel):
    segment_id: uuid.UUID
    source: str | None
    start_ms: int
    end_ms: int
    speaker: str | None
    text: str


class CompareRowOut(BaseModel):
    start_ms: int
    end_ms: int
    a: list[LineOut]
    b: list[LineOut]
    similarity: int


class CompareOut(BaseModel):
    a: uuid.UUID
    b: uuid.UUID
    rows: list[CompareRowOut]
    differing: int
    similarity: int


@router.get(
    "/conversations/{conversation_id}/transcript-versions/compare", response_model=CompareOut
)
def compare_versions(
    a: uuid.UUID,
    b: uuid.UUID,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> CompareOut:
    """Two versions side by side, moment by moment (the redacted view)."""
    try:
        result = service.compare(db, conversation, a, b)
    except RunError as exc:
        raise _fail(exc) from exc
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="transcript_compare",
        resource_id=conversation.id,
        details={"a": str(result.a.id), "b": str(result.b.id), "rows": len(result.rows)},
        request=request,
    )
    db.commit()
    return CompareOut(
        a=result.a.id,
        b=result.b.id,
        rows=[
            CompareRowOut(
                start_ms=r.start_ms,
                end_ms=r.end_ms,
                a=[LineOut(**x.__dict__) for x in r.a],
                b=[LineOut(**x.__dict__) for x in r.b],
                similarity=r.similarity,
            )
            for r in result.rows
        ],
        differing=result.differing,
        similarity=result.similarity,
    )


class CarryItemOut(BaseModel):
    segment_id: uuid.UUID
    start_ms: int
    end_ms: int
    source: str | None
    corrected: str
    target_segment_id: uuid.UUID | None
    target_text: str | None
    reason: str | None


@router.get(
    "/conversations/{conversation_id}/transcript-versions/{transcript_id}/carry-over",
    response_model=list[CarryItemOut],
)
def carry_over(
    transcript_id: uuid.UUID,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
) -> list[CarryItemOut]:
    """The current version's corrected lines and where each would go in this one."""
    try:
        target = service.version_of(db, conversation, transcript_id)
    except RunError as exc:
        raise _fail(exc) from exc
    items = service.carry_plan(db, conversation, target)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="transcript_carry_over",
        resource_id=conversation.id,
        details={
            "transcript_id": str(target.id),
            "corrections": len(items),
            "matched": sum(1 for i in items if i.target_segment_id),
        },
        request=request,
    )
    db.commit()
    return [CarryItemOut(**i.__dict__) for i in items]


class ChooseIn(BaseModel):
    # Corrected lines of the current version to carry over (from carry-over).
    carry: list[uuid.UUID] = Field(default_factory=list, max_length=5000)


class ChooseOut(BaseModel):
    transcript_id: uuid.UUID
    carried: int
    action_points_kept: bool


@router.post(
    "/conversations/{conversation_id}/transcript-versions/{transcript_id}/choose",
    response_model=ChooseOut,
)
def choose_version(
    transcript_id: uuid.UUID,
    body: ChooseIn,
    conversation: EditableConversation,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    request: Request,
) -> ChooseOut:
    """Make this version current (owner and editors), carrying the chosen corrections.
    409 while the meeting is being processed or the version is still being prepared."""
    try:
        target = service.version_of(db, conversation, transcript_id)
        done = service.choose(db, queue, conversation, user, target, set(body.carry))
    except RunError as exc:
        raise _fail(exc) from exc
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="current_transcript",
        resource_id=conversation.id,
        details=done,
        request=request,
    )
    db.commit()
    return ChooseOut(
        transcript_id=target.id,
        carried=done["carried"],
        action_points_kept=done["action_points_kept"],
    )
