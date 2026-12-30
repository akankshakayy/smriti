"""What the release check on the R730 may read (plan 10.80; service token of scope
`release_check`, and nothing else can): the list of test excerpts and each one's sound.
Every call is audited, without content. An excerpt whose meeting is past its retention
is not served even before `purge` reaches it.

- GET /worker/test-excerpts        ids, kinds and seconds
- GET /worker/test-excerpts/{id}   the excerpt (WAV)"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.api.deps import AppSettings, AppStorage, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.remote_asr.models import SCOPE_RELEASE_CHECK, ServiceToken
from smriti_backend.remote_asr.service import find_token
from smriti_backend.test_excerpts.models import TestExcerpt
from smriti_backend.test_excerpts.service import past_retention, unseal

router = APIRouter(prefix="/worker/test-excerpts", tags=["remote worker"])
_bearer = HTTPBearer(auto_error=False)


def release_check_token(
    db: DbSession,
    factory: SessionFactory,
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> ServiceToken:
    row = find_token(db, credentials.credentials) if credentials else None
    if row is None or row.scope != SCOPE_RELEASE_CHECK:
        record_now(
            factory,
            actor_id=None,
            action=AuditAction.READ,
            resource_type="service_token",
            outcome=AuditOutcome.DENIED,
            details={
                "reason": "unknown or revoked token" if credentials else "no token",
                "api": "test-excerpts",
            },
            request=request,
        )
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            detail="invalid service token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    row.last_seen_at = datetime.now(UTC)
    db.commit()
    return row


Token = Annotated[ServiceToken, Depends(release_check_token)]


class ExcerptOut(BaseModel):
    id: uuid.UUID
    kind: str
    seconds: float


@router.get("", response_model=list[ExcerptOut])
def list_excerpts(token: Token, db: DbSession, request: Request) -> list[ExcerptOut]:
    rows = [
        r
        for r in db.scalars(
            select(TestExcerpt)
            .where(TestExcerpt.organization_id == token.organization_id)
            .order_by(TestExcerpt.created_at, TestExcerpt.id)
        )
        if not past_retention(db, r.conversation_id)
    ]
    record(
        db,
        actor_id=None,
        action=AuditAction.READ,
        resource_type="test_excerpt",
        details={"service_token": str(token.id), "listed": len(rows)},
        request=request,
    )
    db.commit()
    return [ExcerptOut(id=r.id, kind=r.kind, seconds=(r.end_ms - r.start_ms) / 1000) for r in rows]


@router.get("/{excerpt_id}")
def get_excerpt(
    excerpt_id: uuid.UUID,
    token: Token,
    db: DbSession,
    storage: AppStorage,
    settings: AppSettings,
    request: Request,
) -> Response:
    row = db.get(TestExcerpt, excerpt_id)
    if (
        row is None
        or row.organization_id != token.organization_id
        or past_retention(db, row.conversation_id)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="excerpt not found")
    with storage.open(row.storage_key) as f:
        sound = unseal(f.read(), row.id, settings)
    record(
        db,
        actor_id=None,
        action=AuditAction.READ,
        resource_type="test_excerpt",
        resource_id=row.id,
        details={"service_token": str(token.id), "conversation_id": str(row.conversation_id)},
        request=request,
    )
    db.commit()
    return Response(sound, media_type="audio/wav", headers={"Cache-Control": "no-store"})
