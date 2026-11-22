"""The generic maker-checker workflow (plan task 13.1).

    req = file_request(db, "break_glass", {...}, maker)          # pending
    decide(db, req.id, checker, approve=True, comment="ok")      # applies it

A kind registers what approving it does (`register(kind, apply)`); `apply` runs
in the decision's transaction and returns a result to keep with the request.
The maker can never decide their own request: `decide` refuses it
(SelfApprovalError) and a CHECK constraint backs that up in the database.
Callers audit and commit.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from smriti_backend.auth.models import User
from smriti_backend.governance.models import ApprovalRequest, RequestStatus

Apply = Callable[[Session, ApprovalRequest, User], dict[str, Any]]
_APPLY: dict[str, Apply] = {}


class SelfApprovalError(Exception):
    """The maker tried to decide their own request."""


class DecisionError(Exception):
    """Already decided, or the change can no longer be applied."""


def register(kind: str, apply: Apply) -> None:
    _APPLY[kind] = apply


def file_request(db: Session, kind: str, payload: dict[str, Any], maker: User) -> ApprovalRequest:
    if kind not in _APPLY:
        raise ValueError(f"unknown approval kind {kind!r}")
    row = ApprovalRequest(
        id=uuid.uuid4(),
        kind=kind,
        payload=payload,
        requested_by=maker.id,
        status=RequestStatus.PENDING,
    )
    db.add(row)
    db.flush()
    return row


def decide(
    db: Session,
    request_id: uuid.UUID,
    checker: User,
    *,
    approve: bool,
    comment: str | None = None,
) -> ApprovalRequest:
    row = db.get(ApprovalRequest, request_id, with_for_update=True)
    if row is None:
        raise LookupError("approval request not found")
    if row.requested_by == checker.id:
        raise SelfApprovalError("the maker of a request cannot decide it")
    if row.status != RequestStatus.PENDING:
        raise DecisionError(f"already {row.status.value}")
    row.decided_by = checker.id
    row.decided_at = datetime.now(UTC)
    row.comment = comment
    if approve:
        row.result = _APPLY[row.kind](db, row, checker)
        row.status = RequestStatus.APPROVED
    else:
        row.status = RequestStatus.REJECTED
    db.flush()
    return row
