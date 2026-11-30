"""GET/PUT /admin/ai: the global AI kill switch. Admins only; every change is
audited with its reason, and reading it is audited too."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.killswitch.service import ai_setting, set_ai_enabled
from smriti_backend.orgs.scope import OperatorAdmin

router = APIRouter(prefix="/admin/ai", tags=["admin"])


class AISwitchOut(BaseModel):
    enabled: bool
    updated_at: datetime | None
    updated_by: uuid.UUID | None
    reason: str | None


class AISwitchIn(BaseModel):
    enabled: bool
    # Why (e.g. the incident): kept with the setting and in the audit log.
    reason: str = Field(min_length=5, max_length=2000)


def _out(db: DbSession) -> AISwitchOut:
    row = ai_setting(db)
    if row is None:
        return AISwitchOut(enabled=True, updated_at=None, updated_by=None, reason=None)
    return AISwitchOut(
        enabled=bool(row.value), updated_at=row.updated_at, updated_by=row.updated_by,
        reason=row.reason,
    )  # fmt: skip


@router.get("", response_model=AISwitchOut)
def get_switch(admin: AdminUser, db: DbSession, request: Request) -> AISwitchOut:
    out = _out(db)
    record(db, actor_id=admin.id, action=AuditAction.READ, resource_type="ai_switch",
           details={"enabled": out.enabled}, request=request)  # fmt: skip
    db.commit()
    return out


@router.put("", response_model=AISwitchOut)
def put_switch(
    body: AISwitchIn, admin: OperatorAdmin, db: DbSession, request: Request
) -> AISwitchOut:
    """Off: the next LLM or embedding call anywhere fails, running agent runs stop at
    their next step, the worker leaves AI stages waiting, and new questions get 503.
    Uploads, transcription and diarization carry on."""
    before = _out(db).enabled
    set_ai_enabled(db, admin, body.enabled, body.reason)
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.EDIT,
        resource_type="ai_switch",
        details={"enabled": {"from": before, "to": body.enabled}, "reason": body.reason},
        request=request,
    )
    db.commit()
    return _out(db)
