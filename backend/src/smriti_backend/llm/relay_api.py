"""The API the on-prem LLM relay calls (plan 10.24; service token with scope `llm`).

The token can only claim a waiting LLM call, and send back its reply or its failure.
The host's Ollama serves the whole install, so the relay claims every organization's
calls (as the app's own worker would). Claims, replies and failures are audited
(actor: none; the token id, purpose and sizes only, never the text). A revoked or
unknown token gets 401 (audited as denied).

- POST /worker/llm/claim -> 204, or the call (id, lease_token, model, messages, params)
- POST /worker/llm/requests/{id}/result  {lease_token, reply, model, tokens}
- POST /worker/llm/requests/{id}/fail    {lease_token, error}  (the error's type only)
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from smriti_backend.api.deps import AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.llm.relay_models import LLMRelayRequest
from smriti_backend.remote_asr.models import SCOPE_LLM, ServiceToken
from smriti_backend.remote_asr.service import find_token

router = APIRouter(prefix="/worker/llm", tags=["remote worker"])
_bearer = HTTPBearer(auto_error=False)


def relay_token(
    db: DbSession,
    factory: SessionFactory,
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> ServiceToken:
    row = find_token(db, credentials.credentials) if credentials else None
    if row is None or row.scope != SCOPE_LLM:
        record_now(
            factory,
            actor_id=None,
            action=AuditAction.READ,
            resource_type="service_token",
            outcome=AuditOutcome.DENIED,
            details={"reason": "unknown or revoked token" if credentials else "no token",
                     "api": "llm"},
            request=request,
        )  # fmt: skip
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            detail="invalid service token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    row.last_seen_at = datetime.now(UTC)
    db.commit()
    return row


Token = Annotated[ServiceToken, Depends(relay_token)]


def _audit(db: DbSession, token: ServiceToken, action: AuditAction, row: LLMRelayRequest,
           **details: object) -> None:  # fmt: skip
    record(
        db,
        actor_id=None,
        action=action,
        resource_type="llm_relay_request",
        resource_id=row.id,
        details={
            "service_token": str(token.id),
            "purpose": row.purpose,
            "conversation_id": str(row.conversation_id) if row.conversation_id else None,
            **details,
        },
    )


class CallOut(BaseModel):
    id: uuid.UUID
    lease_token: uuid.UUID
    purpose: str
    model: str
    messages: list[dict[str, str]]
    params: dict[str, Any]


@router.post("/claim", response_model=CallOut, responses={204: {"description": "no work"}})
def claim(token: Token, db: DbSession, settings: AppSettings) -> CallOut | Response:
    now = datetime.now(UTC)
    row = db.scalar(
        select(LLMRelayRequest)
        .where(
            or_(
                LLMRelayRequest.status == "pending",
                # A relay that died while running it: taken back after its lease.
                (LLMRelayRequest.status == "running") & (LLMRelayRequest.lease_expires_at < now),
            )
        )
        .order_by(LLMRelayRequest.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if row is None:
        db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    row.status = "running"
    row.lease_token = uuid.uuid4()
    row.lease_expires_at = now + timedelta(seconds=settings.llm_relay_timeout_seconds)
    _audit(db, token, AuditAction.READ, row, messages=len(row.messages),
           chars=sum(len(m.get("content", "")) for m in row.messages))  # fmt: skip
    out = CallOut(
        id=row.id,
        lease_token=row.lease_token,
        purpose=row.purpose,
        model=row.model,
        messages=row.messages,
        params=row.params,
    )
    db.commit()
    return out


def _held(db: DbSession, request_id: uuid.UUID, lease: uuid.UUID) -> LLMRelayRequest:
    row = db.get(LLMRelayRequest, request_id, with_for_update=True)
    if row is None or row.status != "running" or row.lease_token != lease:
        raise HTTPException(status.HTTP_409_CONFLICT, "not held by this relay")
    return row


class ResultIn(BaseModel):
    lease_token: uuid.UUID
    reply: str = Field(max_length=2_000_000)
    model: str | None = Field(default=None, max_length=200)
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)


@router.post("/requests/{request_id}/result", status_code=status.HTTP_202_ACCEPTED)
def result(request_id: uuid.UUID, body: ResultIn, token: Token, db: DbSession) -> dict[str, str]:
    row = _held(db, request_id, body.lease_token)
    row.status, row.reply, row.reply_model = "done", body.reply, body.model
    row.prompt_tokens, row.completion_tokens = body.prompt_tokens, body.completion_tokens
    row.finished_at = datetime.now(UTC)
    _audit(db, token, AuditAction.CREATE, row, reply_chars=len(body.reply))
    db.commit()
    return {"status": "done"}


class FailIn(BaseModel):
    lease_token: uuid.UUID
    # The error's type only (e.g. "ReadTimeout"), never a message that could hold text.
    error: str = Field(max_length=80, pattern=r"^[A-Za-z0-9_.]+$")


@router.post("/requests/{request_id}/fail")
def fail(request_id: uuid.UUID, body: FailIn, token: Token, db: DbSession) -> dict[str, str]:
    row = _held(db, request_id, body.lease_token)
    row.status, row.error, row.finished_at = "failed", body.error, datetime.now(UTC)
    _audit(db, token, AuditAction.UPDATE, row, error=body.error)
    db.commit()
    return {"status": "failed"}
