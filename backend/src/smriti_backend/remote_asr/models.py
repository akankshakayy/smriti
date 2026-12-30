"""Service tokens for remote workers (the Indic worker on the R730 host).

A token is not a user: it belongs to one organization, has one scope
(`transcription`: claim that organization's remote transcription jobs, fetch their
audio, report progress and results) and can be revoked at once. Only its SHA-256 is
stored; the token itself exists in the eko-deploy secret store and the worker's
`.env`, never in the database, a log or a response.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped

SCOPE_TRANSCRIPTION = "transcription"
# The on-prem LLM relay (10.24): claim LLM calls waiting for the host's Ollama.
SCOPE_LLM = "llm"
SCOPE_VOICE = "voice"  # the R730 voice-model runner (10.60): voice eval embeddings only
SCOPE_RELEASE_CHECK = "release_check"  # the release check (10.80): test excerpts only


class ServiceToken(OrgScoped, Base):
    __tablename__ = "service_tokens"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100))
    scope: Mapped[str] = mapped_column(String(40), default=SCOPE_TRANSCRIPTION)
    token_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # The worker is "alive" while it keeps calling in (claims and heartbeats).
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
