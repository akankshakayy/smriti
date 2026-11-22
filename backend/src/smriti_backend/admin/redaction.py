"""Meeting text in the admin API (plan task 3.5.1, follow-up).

Admin endpoints return metadata only by default: ids, timings, model, template
version, token counts, status, error type, edit distance and lengths. Prompts,
replies, before/after text, questions, answers and tool arguments/results become
REDACTED. A row's full content is returned only when the admin holds an active
break-glass grant for the conversation the row belongs to, and that read is
audited as `break_glass_read`. Rows with no conversation stay redacted (a Q&A
prompt may hold text of several meetings).
"""

import json
import uuid
from collections.abc import Iterable
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from smriti_backend.access.break_glass import audit_reads, grants_used
from smriti_backend.auth.models import User

REDACTED = "[redacted]"
# Telemetry properties that are metadata (what the server emits); any other key
# may carry text a client sent, so it is redacted.
METADATA_PROPERTIES = frozenset(
    {
        "attempt", "chars", "claims", "decision", "duration_ms", "edited", "error",
        "excluded_sources", "max_attempts", "outcome", "risk", "scoped", "stage", "tool",
    }
)  # fmt: skip


def redact_properties(properties: dict[str, Any], full: bool) -> tuple[dict[str, Any], bool]:
    """Metadata keys as they are, others REDACTED. Returns them and whether any was."""
    if full:
        return properties, False
    out = {k: v if k in METADATA_PROPERTIES else REDACTED for k, v in properties.items()}
    return out, out != properties


def error_type(error: str | None) -> str | None:
    """'LLMError: endpoint said ...' -> 'LLMError' (messages may quote content)."""
    if not error:
        return error
    head = error.split(":", 1)[0].strip()
    return head if head.isidentifier() else "Error"


def size(value: object) -> int | None:
    """Characters of a text, or of a JSON value's text, for the metadata."""
    if value is None:
        return None
    if isinstance(value, str):
        return len(value)
    return len(json.dumps(value, ensure_ascii=False, default=str))


class Unsealer:
    """Which conversations this admin may see in full (active break-glass grants),
    and the audit of each full read."""

    def __init__(
        self, db: Session, admin: User, conversation_ids: Iterable[uuid.UUID | None]
    ) -> None:
        self._db = db
        self._admin = admin
        self._open = set(grants_used(db, admin, {c for c in conversation_ids if c is not None}))
        self.read: set[uuid.UUID] = set()

    def full(self, conversation_id: uuid.UUID | None) -> bool:
        if conversation_id is not None and conversation_id in self._open:
            self.read.add(conversation_id)
            return True
        return False

    def audit(self, via: str, request: Request | None) -> None:
        """Add a break_glass_read entry for every conversation shown in full (the
        caller commits)."""
        if self.read:
            audit_reads(self._db, self._admin, self.read, via=via, request=request)


def redact(value: Any, full: bool) -> Any:  # noqa: ANN401
    """The value itself, or REDACTED (None stays None: there was nothing)."""
    if full or value is None:
        return value
    return REDACTED
