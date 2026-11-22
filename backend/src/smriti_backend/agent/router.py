"""Approvals: a person decides on a write or external tool call an agent wants
to make on their behalf (approve, reject, or edit the arguments and approve)."""

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from smriti_backend.admin.redaction import error_type, redact
from smriti_backend.agent.harness import ApprovalError, decide
from smriti_backend.agent.models import ApprovalStatus, ToolApproval
from smriti_backend.api.deps import DbSession, SessionFactory
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.telemetry.router import Telemetry

router = APIRouter(tags=["approvals"])


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    run_id: uuid.UUID
    tool_name: str
    risk: str
    # The tool's arguments and result: "[redacted]" for anyone but the user it
    # acts for, unless they hold a break-glass grant (admin API).
    arguments: dict[str, Any] | str
    approved_arguments: dict[str, Any] | str | None
    status: ApprovalStatus
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    result: Any | None
    error: str | None
    redacted: bool = False


def redacted_approval(row: ToolApproval) -> ApprovalOut:
    """Status and timings only: no arguments, result or error message."""
    out = ApprovalOut.model_validate(row)
    out.arguments = redact(out.arguments, False)
    out.approved_arguments = redact(out.approved_arguments, False)
    out.result = redact(out.result, False)
    out.error = error_type(out.error)
    out.redacted = True
    return out


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    # Edit-then-approve: the arguments to run the tool with instead.
    arguments: dict[str, Any] | None = None


@router.get("/approvals", response_model=list[ApprovalOut])
def my_approvals(
    user: CurrentUser,
    db: DbSession,
    request: Request,
    approval_status: ApprovalStatus = ApprovalStatus.PENDING,
) -> list[ToolApproval]:
    """Tool calls agents want to make for you."""
    rows = list(
        db.scalars(
            select(ToolApproval)
            .where(ToolApproval.requested_for == user.id, ToolApproval.status == approval_status)
            .order_by(ToolApproval.created_at)
        )
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="tool_approval",
        details={"status": approval_status.value, "count": len(rows)},
        request=request,
    )
    db.commit()
    return rows


@router.post("/approvals/{approval_id}/decision", response_model=ApprovalOut)
def decide_approval(
    approval_id: uuid.UUID,
    body: DecisionIn,
    user: CurrentUser,
    factory: SessionFactory,
    telemetry: Telemetry,
) -> ApprovalOut:
    """Approve (the tool runs now, with the requester's permissions) or reject. 404
    unless the call is yours (or you are an admin); 409 if already decided or the
    tool is off. An admin deciding someone else's call gets the decision only,
    never the arguments or the tool's result."""
    try:
        decided = decide(
            factory,
            approval_id,
            user,
            approve=body.decision == "approve",
            arguments=body.arguments,
            telemetry=telemetry,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="approval not found") from exc
    except ApprovalError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if decided.requested_for != user.id:
        return redacted_approval(decided)
    return ApprovalOut.model_validate(decided)
