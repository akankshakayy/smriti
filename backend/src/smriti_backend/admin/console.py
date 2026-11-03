"""Read-only admin API for the operator console (CLAUDE.md, "Zero UI": traces,
snapshots and telemetry are for operators, not employees). Admins only; every
read is audited, like any other access to meeting content."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from smriti_backend.agent.harness import tool_enabled
from smriti_backend.agent.models import (
    AgentRun,
    AgentStep,
    ApprovalStatus,
    RunStatus,
    StepKind,
    StepStatus,
    ToolApproval,
    ToolSetting,
)
from smriti_backend.agent.router import ApprovalOut
from smriti_backend.agent.tools import REGISTRY, RiskLevel
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.telemetry.events import EventType
from smriti_backend.telemetry.models import TelemetryEvent
from smriti_backend.telemetry.router import Telemetry

router = APIRouter(prefix="/admin", tags=["admin console"])

Limit = Annotated[int, Query(ge=1, le=500)]


def _audit(db: DbSession, admin: AdminUser, request: Request, kind: str, **details: Any) -> None:  # noqa: ANN401
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type=kind,
        resource_id=details.pop("resource_id", None),
        details={k: str(v) for k, v in details.items() if v is not None},
        request=request,
    )
    db.commit()


# --- telemetry ------------------------------------------------------------------


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_type: EventType
    occurred_at: datetime
    recorded_at: datetime
    user_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    resource_type: str | None
    resource_id: str | None
    before_text: str | None
    after_text: str | None
    edit_distance: int | None
    properties: dict[str, Any]


class TelemetryStatsOut(BaseModel):
    pending: int
    emitted: int
    written: int
    dropped_full: int
    dropped_no_access: int
    failed_flushes: int


@router.get("/events", response_model=list[EventOut])
def list_events(
    admin: AdminUser,
    db: DbSession,
    request: Request,
    event_type: EventType | None = None,
    conversation_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    before: datetime | None = None,
    limit: Limit = 100,
) -> list[TelemetryEvent]:
    """Newest first; page with `before` = the last row's occurred_at."""
    stmt = select(TelemetryEvent).order_by(TelemetryEvent.occurred_at.desc()).limit(limit)
    if event_type is not None:
        stmt = stmt.where(TelemetryEvent.event_type == event_type)
    if conversation_id is not None:
        stmt = stmt.where(TelemetryEvent.conversation_id == conversation_id)
    if user_id is not None:
        stmt = stmt.where(TelemetryEvent.user_id == user_id)
    if before is not None:
        stmt = stmt.where(TelemetryEvent.occurred_at < before)
    rows = list(db.scalars(stmt))
    _audit(db, admin, request, "telemetry_event", event_type=event_type, count=len(rows))
    return rows


@router.get("/events/{event_id}", response_model=EventOut)
def get_event(
    event_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request
) -> TelemetryEvent:
    row = db.get(TelemetryEvent, event_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="event not found")
    _audit(db, admin, request, "telemetry_event", resource_id=event_id)
    return row


@router.get("/telemetry/stats", response_model=TelemetryStatsOut)
def telemetry_stats(admin: AdminUser, telemetry: Telemetry) -> TelemetryStatsOut:
    """The background writer's counters since this API process started."""
    s = telemetry.stats
    return TelemetryStatsOut(
        pending=telemetry.pending(),
        emitted=s.emitted,
        written=s.written,
        dropped_full=s.dropped_full,
        dropped_no_access=s.dropped_no_access,
        failed_flushes=s.failed_flushes,
    )


# --- LLM snapshots --------------------------------------------------------------


class SnapshotSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    purpose: str
    conversation_id: uuid.UUID | None
    template_name: str
    template_version: int
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_ms: int
    status: SnapshotStatus


class SnapshotOut(SnapshotSummaryOut):
    endpoint: str
    params: dict[str, Any]
    messages: list[dict[str, str]]
    context: list[dict[str, Any]]
    output: str | None
    finish_reason: str | None
    error: str | None


@router.get("/snapshots", response_model=list[SnapshotSummaryOut])
def list_snapshots(
    admin: AdminUser,
    db: DbSession,
    request: Request,
    purpose: str | None = None,
    template_name: str | None = None,
    conversation_id: uuid.UUID | None = None,
    snapshot_status: Annotated[SnapshotStatus | None, Query(alias="status")] = None,
    before: datetime | None = None,
    limit: Limit = 100,
) -> list[LLMSnapshot]:
    """Newest first, without the prompt and reply (GET /admin/snapshots/{id} has them)."""
    stmt = select(LLMSnapshot).order_by(LLMSnapshot.created_at.desc()).limit(limit)
    if purpose is not None:
        stmt = stmt.where(LLMSnapshot.purpose == purpose)
    if template_name is not None:
        stmt = stmt.where(LLMSnapshot.template_name == template_name)
    if conversation_id is not None:
        stmt = stmt.where(LLMSnapshot.conversation_id == conversation_id)
    if snapshot_status is not None:
        stmt = stmt.where(LLMSnapshot.status == snapshot_status)
    if before is not None:
        stmt = stmt.where(LLMSnapshot.created_at < before)
    rows = list(db.scalars(stmt))
    _audit(db, admin, request, "llm_snapshot", purpose=purpose, count=len(rows))
    return rows


@router.get("/snapshots/{snapshot_id}", response_model=SnapshotOut)
def get_snapshot(
    snapshot_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request
) -> LLMSnapshot:
    row = db.get(LLMSnapshot, snapshot_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="snapshot not found")
    _audit(db, admin, request, "llm_snapshot", resource_id=snapshot_id)
    return row


# --- tools ----------------------------------------------------------------------


class ToolOut(BaseModel):
    name: str
    description: str
    risk: RiskLevel
    # Write and external tools pause for a person's approval.
    needs_approval: bool
    enabled: bool
    # The JSON schema of its arguments.
    parameters: dict[str, Any]


class ToolUpdate(BaseModel):
    enabled: bool


def _tool_out(db: DbSession, name: str) -> ToolOut:
    tool = REGISTRY.get(name)
    if tool is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tool not found")
    return ToolOut(
        name=tool.name,
        description=tool.description,
        risk=tool.risk,
        needs_approval=tool.needs_approval,
        enabled=tool_enabled(db, tool),
        parameters=tool.schema,
    )


@router.get("/tools", response_model=list[ToolOut])
def list_tools(admin: AdminUser, db: DbSession) -> list[ToolOut]:
    return [_tool_out(db, t.name) for t in REGISTRY.all()]


@router.patch("/tools/{name}", response_model=ToolOut)
def set_tool_enabled(
    name: str, body: ToolUpdate, admin: AdminUser, db: DbSession, request: Request
) -> ToolOut:
    """The kill switch: takes effect on the next call, in every process."""
    _tool_out(db, name)  # 404 for unknown tools
    setting = db.get(ToolSetting, name, with_for_update=True)
    if setting is None:
        setting = ToolSetting(name=name, enabled=body.enabled, updated_by=admin.id)
        db.add(setting)
    else:
        setting.enabled = body.enabled
        setting.updated_by = admin.id
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.EDIT,
        resource_type="tool",
        resource_id=name,
        details={"enabled": body.enabled},
        request=request,
    )
    db.commit()
    return _tool_out(db, name)


# --- agent runs -----------------------------------------------------------------


class StepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    position: int
    created_at: datetime
    kind: StepKind
    snapshot_id: uuid.UUID | None
    tool_name: str | None
    arguments: dict[str, Any] | None
    result_size: int | None
    duration_ms: int
    status: StepStatus
    error: str | None
    approval_id: uuid.UUID | None


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    finished_at: datetime | None
    user_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    purpose: str
    goal: str | None
    status: RunStatus
    error: str | None


class RunDetailOut(RunOut):
    steps: list[StepOut]


@router.get("/agent-runs", response_model=list[RunOut])
def list_runs(
    admin: AdminUser,
    db: DbSession,
    request: Request,
    run_status: Annotated[RunStatus | None, Query(alias="status")] = None,
    user_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | None = None,
    before: datetime | None = None,
    limit: Limit = 100,
) -> list[AgentRun]:
    stmt = select(AgentRun).order_by(AgentRun.created_at.desc()).limit(limit)
    if run_status is not None:
        stmt = stmt.where(AgentRun.status == run_status)
    if user_id is not None:
        stmt = stmt.where(AgentRun.user_id == user_id)
    if conversation_id is not None:
        stmt = stmt.where(AgentRun.conversation_id == conversation_id)
    if before is not None:
        stmt = stmt.where(AgentRun.created_at < before)
    rows = list(db.scalars(stmt))
    _audit(db, admin, request, "agent_run", count=len(rows))
    return rows


@router.get("/agent-runs/{run_id}", response_model=RunDetailOut)
def get_run(run_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request) -> RunDetailOut:
    """A run with every step, in order; each step's snapshot is at /admin/snapshots/{id}."""
    run = db.get(AgentRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="agent run not found")
    steps = db.scalars(
        select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.position)
    ).all()
    out = RunDetailOut(
        **RunOut.model_validate(run).model_dump(),
        steps=[StepOut.model_validate(s) for s in steps],
    )
    _audit(db, admin, request, "agent_run", resource_id=run_id)
    return out


@router.get("/approvals", response_model=list[ApprovalOut])
def list_approvals(
    admin: AdminUser,
    db: DbSession,
    request: Request,
    approval_status: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
    limit: Limit = 100,
) -> list[ToolApproval]:
    stmt = select(ToolApproval).order_by(ToolApproval.created_at.desc()).limit(limit)
    if approval_status is not None:
        stmt = stmt.where(ToolApproval.status == approval_status)
    rows = list(db.scalars(stmt))
    _audit(db, admin, request, "tool_approval", count=len(rows))
    return rows
