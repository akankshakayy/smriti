"""Performance metrics API (plans 16.2, 16.3, 16.7). Numbers only, never meeting
content, so no break-glass is involved; every read is audited.

    GET  /conversations/{id}/metrics        the meeting's owner (the Metrics tab)
    GET  /admin/performance?from=&to=       admins: the dashboard (local dates)
    GET  /admin/performance/meetings/{id}   admins: one meeting's numbers
    GET  /admin/performance/summary-times   admins: where summary time goes (10.25)
    GET  /admin/eval-runs?suite=            admins: eval results over time
    POST /admin/eval-runs                   admins: import a `make eval` result file
"""

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select

from smriti_backend.access.dependencies import require_conversation_access
from smriti_backend.access.models import AccessLevel
from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser, CurrentUser
from smriti_backend.conversations.models import Conversation
from smriti_backend.metrics.dashboard import dashboard
from smriti_backend.metrics.evals import SUITES, import_result, run_out
from smriti_backend.metrics.meeting import Rates, meeting_metrics
from smriti_backend.metrics.models import EvalRun
from smriti_backend.metrics.summary_times import DEFAULT_LIMIT, MAX_LIMIT, summary_times
from smriti_backend.orgs.scope import OperatorAdmin, is_operator_admin

router = APIRouter(tags=["metrics"])

OwnerConversation = Annotated[
    Conversation,
    Depends(require_conversation_access(AccessLevel.OWNER, AuditAction.READ)),
]


def _audit(
    db: DbSession,
    user_id: uuid.UUID,
    request: Request,
    kind: str,
    resource_id: object | None = None,
    action: AuditAction = AuditAction.READ,
    **details: object,
) -> None:
    record(
        db,
        actor_id=user_id,
        action=action,
        resource_type=kind,
        resource_id=resource_id,
        details={k: str(v) for k, v in details.items() if v is not None},
        request=request,
    )
    db.commit()


@router.get("/conversations/{conversation_id}/metrics")
def conversation_metrics(
    conversation: OwnerConversation,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> dict[str, Any]:
    metrics = meeting_metrics(db, [conversation.id], Rates.of(settings))[conversation.id]
    _audit(db, user.id, request, "meeting_metrics", conversation.id)
    return metrics


@router.get("/admin/performance")
def performance(
    admin: AdminUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> dict[str, Any]:
    if start and end and (end - start).days > 400:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "at most 400 days at a time")
    out = dashboard(
        db,
        settings,
        start,
        end,
        organization_id=admin.organization_id,
        operator=is_operator_admin(db, admin),
    )
    _audit(db, admin.id, request, "performance_dashboard", start=out["from"], to=out["to"])
    return out


@router.get("/admin/performance/summary-times")
def performance_summary_times(
    admin: AdminUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """The newest summarized meetings of the admin's organization, step by step."""
    out = summary_times(db, Rates.of(settings), limit, admin.organization_id)
    _audit(db, admin.id, request, "summary_times", limit=limit)
    return out


@router.get("/admin/performance/meetings/{conversation_id}")
def performance_meeting(
    conversation_id: uuid.UUID,
    admin: AdminUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> dict[str, Any]:
    meeting = db.get(Conversation, conversation_id)
    metrics = None
    if meeting is not None and meeting.organization_id == admin.organization_id:
        metrics = meeting_metrics(db, [conversation_id], Rates.of(settings)).get(conversation_id)
    if metrics is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    _audit(db, admin.id, request, "meeting_metrics", conversation_id)
    return metrics


@router.get("/admin/eval-runs")
def eval_runs(
    admin: AdminUser,
    db: DbSession,
    request: Request,
    suite: str | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 300,
) -> dict[str, Any]:
    stmt = select(EvalRun).order_by(EvalRun.run_at.desc()).limit(limit)
    if suite:
        stmt = stmt.where(EvalRun.suite == suite)
    runs = list(db.scalars(stmt))
    _audit(db, admin.id, request, "eval_runs", suite=suite, count=len(runs))
    return {"suites": SUITES, "runs": [run_out(r) for r in reversed(runs)]}


@router.post("/admin/eval-runs", status_code=status.HTTP_201_CREATED)
def import_eval_run(
    body: dict[str, Any],
    admin: OperatorAdmin,
    db: DbSession,
    request: Request,
    filename: str | None = None,
) -> dict[str, Any]:
    try:
        run = import_result(db, body, filename)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    out = run_out(run)
    _audit(
        db, admin.id, request, "eval_run", run.id, AuditAction.CREATE,
        suite=run.suite, run_at=out["run_at"], samples=run.sample_count,
    )  # fmt: skip
    return out
