"""The LLM gateway: the only way to call the LLM (CLAUDE.md product principles).

Every call takes a prompt rendered from the registry (`llm.prompts`) and writes
a context snapshot (`llm.models.LLMSnapshot`), success or failure, before the
caller sees the result. A call whose snapshot cannot be written fails: there
are no unrecorded calls.
"""

import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.db import get_sessionmaker
from smriti_backend.llm.client import ChatClient, ChatResult, OpenAICompatibleChat
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.llm.prompts import RenderedPrompt
from smriti_backend.llm.switch import AISwitch, DatabaseAISwitch
from smriti_backend.settings import get_settings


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


class LLMGateway:
    def __init__(
        self, client: ChatClient, store: SnapshotStore, switch: AISwitch | None = None
    ) -> None:
        self._client = client
        self._store = store
        # The global AI kill switch, checked before every call (None: always on).
        self._switch = switch

    @property
    def model_name(self) -> str:
        return self._client.model_name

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
        if self._switch is not None:
            self._switch.check()
        snapshot = LLMSnapshot(
            id=uuid.uuid4(),
            purpose=purpose,
            conversation_id=conversation_id,
            template_name=prompt.template_name,
            template_version=prompt.template_version,
            model=self._client.model_name,
            endpoint=self._client.endpoint,
            params=dict(self._client.params),
            messages=[dict(m) for m in prompt.messages],
            context=[item.to_dict() for item in context],
        )
        started = time.monotonic()
        try:
            result: ChatResult = self._client.complete_json(prompt.messages)
        except Exception as exc:
            snapshot.latency_ms = round((time.monotonic() - started) * 1000)
            snapshot.status = SnapshotStatus.ERROR
            snapshot.error = f"{type(exc).__name__}: {exc}"
            self._store.save(snapshot)
            # Callers that trace (agent steps) link the failure to its snapshot.
            exc.snapshot_id = snapshot.id  # type: ignore[attr-defined]
            raise
        snapshot.latency_ms = round((time.monotonic() - started) * 1000)
        snapshot.status = SnapshotStatus.OK
        snapshot.output = result.text
        snapshot.prompt_tokens = result.prompt_tokens
        snapshot.completion_tokens = result.completion_tokens
        snapshot.finish_reason = result.finish_reason
        self._store.save(snapshot)
        return Completion(result.text, snapshot.id, result.prompt_tokens, result.completion_tokens)


@lru_cache
def get_gateway() -> LLMGateway:
    sessions = get_sessionmaker()
    return LLMGateway(
        OpenAICompatibleChat(get_settings()),
        PostgresSnapshotStore(sessions),
        DatabaseAISwitch(sessions),
    )
