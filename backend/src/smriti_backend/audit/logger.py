"""Audit helper. Call it from every endpoint that reads, edits, shares, exports or deletes.

`record` adds the entry to the caller's session, so it commits (or rolls back)
together with the action it describes. Use `record_now` for outcomes that must
be kept even though the request fails (denied access, failed logins).
"""

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditAction, AuditLog, AuditOutcome


def _client_ip(request: Request | None) -> str | None:
    if request is None or request.client is None:
        return None
    return request.client.host


def record(
    session: Session,
    *,
    actor_id: uuid.UUID | None,
    action: AuditAction,
    resource_type: str,
    resource_id: object | None = None,
    outcome: AuditOutcome = AuditOutcome.SUCCESS,
    details: dict[str, Any] | None = None,
    request: Request | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor_id,
            action=action,
            outcome=outcome,
            resource_type=resource_type,
            resource_id=None if resource_id is None else str(resource_id),
            details=details or {},
            ip_address=_client_ip(request),
        )
    )


def record_now(
    factory: sessionmaker[Session],
    *,
    actor_id: uuid.UUID | None,
    action: AuditAction,
    resource_type: str,
    resource_id: object | None = None,
    outcome: AuditOutcome,
    details: dict[str, Any] | None = None,
    request: Request | None = None,
) -> None:
    """Write an entry in its own transaction, independent of the request's."""
    with factory.begin() as session:
        record(
            session,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            details=details,
            request=request,
        )
