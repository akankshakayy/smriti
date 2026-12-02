"""Service tokens for admins (10.17): see the organization's tokens (never their
value: only a SHA-256 is stored) and revoke one at once. Audited.

- GET  /admin/service-tokens
- POST /admin/service-tokens/{id}/revoke
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.remote_asr.models import ServiceToken

router = APIRouter(prefix="/admin/service-tokens", tags=["service tokens"])


class TokenOut(BaseModel):
    id: uuid.UUID
    name: str
    scope: str
    created_at: datetime
    last_seen_at: datetime | None
    revoked_at: datetime | None
    alive: bool


def _out(row: ServiceToken, settings: AppSettings) -> TokenOut:
    alive = (
        row.revoked_at is None
        and row.last_seen_at is not None
        and (datetime.now(UTC) - row.last_seen_at).total_seconds()
        < settings.indic_worker_alive_seconds
    )
    return TokenOut(
        id=row.id,
        name=row.name,
        scope=row.scope,
        created_at=row.created_at,
        last_seen_at=row.last_seen_at,
        revoked_at=row.revoked_at,
        alive=alive,
    )


@router.get("", response_model=list[TokenOut])
def list_tokens(
    admin: AdminUser, db: DbSession, settings: AppSettings, request: Request
) -> list[TokenOut]:
    rows = db.scalars(
        select(ServiceToken)
        .where(ServiceToken.organization_id == admin.organization_id)
        .order_by(ServiceToken.created_at)
    ).all()
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="service_tokens",
        details={"count": len(rows)},
        request=request,
    )
    db.commit()
    return [_out(r, settings) for r in rows]


@router.post("/{token_id}/revoke", response_model=TokenOut)
def revoke(
    token_id: uuid.UUID,
    admin: AdminUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> TokenOut:
    row = db.get(ServiceToken, token_id, with_for_update=True)
    if row is None or row.organization_id != admin.organization_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="token not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        row.revoked_by = admin.id
        record(
            db,
            actor_id=admin.id,
            action=AuditAction.DELETE,
            resource_type="service_token",
            resource_id=row.id,
            details={"name": row.name, "event": "revoked"},
            request=request,
        )
    db.commit()
    return _out(row, settings)
