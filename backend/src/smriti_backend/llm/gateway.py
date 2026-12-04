"""The LLM gateway: the only way to call the LLM (CLAUDE.md product principles).

Every call takes a prompt rendered from the registry (`llm.prompts`) and writes
a context snapshot (`llm.models.LLMSnapshot`), success or failure, before the
caller sees the result. A call whose snapshot cannot be written fails: there
are no unrecorded calls.

Cloud providers (LLM_PROVIDER=claude_cli, development only; CLAUDE.md rule 1)
pass the `CloudGuard` first: every meeting the call carries (its conversation and
the meetings its context items belong to) must be in CLOUD_ALLOWED_RECORDINGS,
or nothing is sent (`CloudNotAllowedLLMError`, audited as denied). Allowed calls
are audited as exports. So a call carrying meeting content must name it, through
`conversation_id` or its context items.
"""

import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from smriti_backend import cloud
from smriti_backend.audit.logger import record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.db import get_sessionmaker
from smriti_backend.llm.client import ChatClient, ChatResult, LLMConfigError
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.llm.prompts import RenderedPrompt
from smriti_backend.llm.reply_schemas import reply_schema
from smriti_backend.llm.routes import client_for, parse_routes
from smriti_backend.llm.switch import AISwitch, DatabaseAISwitch
from smriti_backend.settings import Settings, get_settings


class CloudNotAllowedLLMError(LLMConfigError, cloud.CloudNotAllowedError):
    """A cloud LLM call refused by rule 1 (nothing was sent); retrying will not help."""


@dataclass(frozen=True)
class ContextItem:
    """One piece of context the prompt was built from."""

    source: str  # "transcript_segment", "summary_point", "document_chunk", ...
    id: str  # its id in Smriti, e.g. a segment UUID
    ref: str | None = None  # how the prompt refers to it, e.g. "S12"
    score: float | None = None  # retrieval score, when it was retrieved
    # Set by the context assembler (its manifest): the layer (global, workspace,
    # session), the block's tokens in the prompt, and the segments it rests on.
    layer: str | None = None
    tokens: int | None = None
    cites: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, object]:
        """For the snapshot. The manifest fields only when set, so callers that do
        not use the assembler store exactly what they did before."""
        data = asdict(self)
        for extra in ("layer", "tokens", "cites"):
            if data[extra] is None:
                del data[extra]
        return data


@dataclass(frozen=True)
class Completion:
    text: str
    snapshot_id: uuid.UUID
    # As the endpoint reported them (None if it reports no usage).
    prompt_tokens: int | None = None
    completion_tokens: int | None = None

    @property
    def tokens(self) -> int:
        return (self.prompt_tokens or 0) + (self.completion_tokens or 0)


class SnapshotStore(Protocol):
    def save(self, snapshot: LLMSnapshot) -> None: ...


class PostgresSnapshotStore:
    """Writes each snapshot in its own transaction, so it survives the caller's
    rollback (a failed job still leaves the record of what the LLM was asked)."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def save(self, snapshot: LLMSnapshot) -> None:
        with self._sessions.begin() as session:
            session.add(snapshot)


class CloudGuard:
    """Rule 1 for cloud LLM calls: development only, allowed meetings only."""

    def __init__(self, settings: Settings, sessions: sessionmaker[Session]) -> None:
        self._settings = settings
        self._sessions = sessions

    def meetings(
        self, conversation_id: uuid.UUID | None, context: Sequence[ContextItem]
    ) -> set[uuid.UUID]:
        ids = cloud.uuids_in(
            [item.id for item in context] + [c for item in context for c in item.cites or ()]
        )
        with self._sessions() as db:
            found = cloud.meetings_in(db, ids)
        return found | ({conversation_id} if conversation_id else set())

    def allows(self, meetings: set[uuid.UUID]) -> bool:
        """Whether a cloud call about these meetings would pass (nothing audited)."""
        try:
            with self._sessions() as db:
                allowed = cloud.llm_allowed_meetings(db, self._settings)
            cloud.check_allowed(self._settings, meetings, what="check", allowed=allowed)
        except cloud.CloudNotAllowedError:
            return False
        return True

    def check(self, provider: str, purpose: str, meetings: set[uuid.UUID]) -> None:
        try:
            with self._sessions() as db:
                allowed = cloud.llm_allowed_meetings(db, self._settings)
            cloud.check_allowed(
                self._settings, meetings, what=f"LLM_PROVIDER={provider}", allowed=allowed
            )
        except cloud.CloudNotAllowedError as exc:
            cloud.audit_refusal(
                self._sessions,
                provider=provider,
                purpose=purpose,
                conversation_ids=meetings,
                reason=str(exc),
            )
            raise CloudNotAllowedLLMError(str(exc)) from None

    def audit_export(
        self, provider: str, purpose: str, meetings: set[uuid.UUID], snapshot_id: uuid.UUID
    ) -> None:
        """Meeting content sent to a cloud provider is an export (rule 5)."""
        record_now(
            self._sessions,
            actor_id=None,
            action=AuditAction.EXPORT,
            resource_type="cloud_provider",
            resource_id=snapshot_id,
            outcome=AuditOutcome.SUCCESS,
            details={
                "provider": provider,
                "purpose": purpose,
                "meeting_ids": sorted(str(c) for c in meetings),
                "snapshot_id": str(snapshot_id),
            },
        )


class LLMGateway:
    def __init__(
        self,
        client: ChatClient,
        store: SnapshotStore,
        switch: AISwitch | None = None,
        guard: CloudGuard | None = None,
        routes: Sequence[tuple[str, ChatClient]] = (),
        onprem: ChatClient | None = None,
    ) -> None:
        self._client = client
        # Per-step clients (LLM_ROUTES, 10.25): (purpose prefix, client), longest first.
        self._routes = sorted(routes, key=lambda r: -len(r[0]))
        # LLM_ONPREM_PROVIDER (10.24): where a cloud call goes when its meetings are not
        # all on the cloud allow-list (instead of being refused).
        self._onprem = onprem
        self._store = store
        # The global AI kill switch, checked before every call (None: always on).
        self._switch = switch
        # Rule 1 for cloud clients. A cloud client without a guard sends nothing.
        self._guard = guard

    @property
    def model_name(self) -> str:
        return self._client.model_name

    @property
    def provider(self) -> str:
        return str(getattr(self._client, "provider", "unknown"))

    @property
    def is_cloud(self) -> bool:
        return bool(getattr(self._client, "is_cloud", False))

    def client_for(self, purpose: str) -> ChatClient:
        """The client a purpose is routed to (LLM_ROUTES), else the default."""
        return next((c for prefix, c in self._routes if purpose.startswith(prefix)), self._client)

    def model_for(self, purpose: str, conversation_id: uuid.UUID | None = None) -> str:
        """The model a call about this meeting would use (routes and the on-prem
        fallback applied), for records such as Summary.model."""
        client = self.client_for(purpose)
        if (
            getattr(client, "is_cloud", False)
            and self._onprem is not None
            and self._guard is not None
            and not self._guard.allows({conversation_id} if conversation_id else set())
        ):
            client = self._onprem
        return str(client.model_name)

    def complete_json(
        self,
        prompt: RenderedPrompt,
        *,
        purpose: str,
        conversation_id: uuid.UUID | None = None,
        context: Sequence[ContextItem] = (),
    ) -> Completion:
        """The LLM's JSON reply to `prompt`; the call is recorded as a snapshot.
        AIDisabledError (nothing is sent) while AI is switched off."""
        client = self.client_for(purpose)
        provider = str(getattr(client, "provider", "unknown"))
        is_cloud = bool(getattr(client, "is_cloud", False))
        if self._switch is not None:
            self._switch.check()
        meetings: set[uuid.UUID] = set()
        if is_cloud:
            if self._guard is None:
                raise CloudNotAllowedLLMError("a cloud LLM client needs the cloud guard")
            meetings = self._guard.meetings(conversation_id, context)
            if self._onprem is not None and not self._guard.allows(meetings):
                # Not allowed in the cloud: the on-prem LLM answers instead (rule 1).
                client, meetings = self._onprem, set()
                provider = str(getattr(client, "provider", "unknown"))
                is_cloud = False
            else:
                self._guard.check(provider, purpose, meetings)
        if hasattr(client, "conversation_id"):  # the relay keeps its row with the meeting
            client.conversation_id = conversation_id  # type: ignore[attr-defined]
            client.purpose = purpose  # type: ignore[attr-defined]
        snapshot = LLMSnapshot(
            id=uuid.uuid4(),
            purpose=purpose,
            conversation_id=conversation_id,
            template_name=prompt.template_name,
            template_version=prompt.template_version,
            provider=provider,
            model=client.model_name,
            endpoint=client.endpoint,
            params=dict(client.params),
            messages=[dict(m) for m in prompt.messages],
            context=[item.to_dict() for item in context],
        )
        started = time.monotonic()
        if getattr(client, "supports_json_schema", False):
            snapshot.params = {
                **snapshot.params,
                "json_schema": reply_schema(prompt.template_name),
            }
        try:
            if getattr(client, "supports_json_schema", False):
                result: ChatResult = client.complete_json(  # type: ignore[call-arg]
                    prompt.messages, json_schema=reply_schema(prompt.template_name)
                )
            else:
                result = client.complete_json(prompt.messages)
        except Exception as exc:
            snapshot.latency_ms = round((time.monotonic() - started) * 1000)
            snapshot.status = SnapshotStatus.ERROR
            snapshot.error = f"{type(exc).__name__}: {exc}"
            self._store.save(snapshot)
            if is_cloud and self._guard is not None:
                self._guard.audit_export(provider, purpose, meetings, snapshot.id)
            # Callers that trace (agent steps) link the failure to its snapshot.
            exc.snapshot_id = snapshot.id  # type: ignore[attr-defined]
            raise
        snapshot.latency_ms = round((time.monotonic() - started) * 1000)
        snapshot.status = SnapshotStatus.OK
        snapshot.output = result.text
        snapshot.prompt_tokens = result.prompt_tokens
        snapshot.completion_tokens = result.completion_tokens
        snapshot.finish_reason = result.finish_reason
        snapshot.cost_usd = getattr(result, "cost_usd", None)
        if result.model:
            snapshot.model = result.model[:200]
        self._store.save(snapshot)
        if is_cloud and self._guard is not None:
            self._guard.audit_export(provider, purpose, meetings, snapshot.id)
        return Completion(result.text, snapshot.id, result.prompt_tokens, result.completion_tokens)


def build_gateway(settings: Settings, sessions: sessionmaker[Session]) -> LLMGateway:
    """The gateway for LLM_PROVIDER (ollama / vllm on premises; claude_cli in development)."""
    client: ChatClient
    client = client_for(settings, settings.llm_provider, None, sessions)
    routes = [
        (r.prefix, client_for(settings, r.provider, r.model, sessions))
        for r in parse_routes(settings.llm_routes)
    ]
    onprem = (
        client_for(settings, settings.llm_onprem_provider, None, sessions)
        if settings.llm_onprem_provider
        else None
    )
    return LLMGateway(
        client,
        PostgresSnapshotStore(sessions),
        DatabaseAISwitch(sessions),
        CloudGuard(settings, sessions),
        routes,
        onprem,
    )


@lru_cache
def get_gateway() -> LLMGateway:
    return build_gateway(get_settings(), get_sessionmaker())
