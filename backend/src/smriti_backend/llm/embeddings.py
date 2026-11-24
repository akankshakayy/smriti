"""Embeddings through the gateway: like every model call, each request is
recorded as an immutable snapshot (inputs, model, endpoint, dimensions, token
count, latency, or the error), in its own transaction.

Embeddings have no prompt template: the snapshot's template is "(embedding)" @0
and its messages are the input texts (role "input"). Vectors are not stored in
the snapshot (the caller stores them where they are used)."""

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from smriti_backend.db import get_sessionmaker
from smriti_backend.llm.client import EmbeddingClient, OpenAICompatibleEmbeddings
from smriti_backend.llm.gateway import ContextItem, PostgresSnapshotStore, SnapshotStore
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.llm.switch import AISwitch, DatabaseAISwitch
from smriti_backend.settings import get_settings

TEMPLATE = "(embedding)"


@dataclass(frozen=True)
class Embeddings:
    vectors: list[list[float]]
    snapshot_id: uuid.UUID


class EmbeddingGateway:
    def __init__(
        self,
        client: EmbeddingClient,
        store: SnapshotStore,
        batch_size: int = 16,
        switch: AISwitch | None = None,
    ) -> None:
        self._client = client
        self._store = store
        self._batch_size = batch_size
        # The global AI kill switch, checked before every call (None: always on).
        self._switch = switch

    @property
    def model_name(self) -> str:
        return self._client.model_name

    @property
    def dimensions(self) -> int:
        return self._client.dimensions

    def embed(
        self,
        texts: Sequence[str],
        *,
        purpose: str,
        conversation_id: uuid.UUID | None = None,
        context: Sequence[ContextItem] = (),
    ) -> list[list[float]]:
        """Vectors for `texts`, in order; one snapshot per batch. AIDisabledError
        (nothing is sent) while AI is switched off."""
        if self._switch is not None:
            self._switch.check()
        vectors: list[list[float]] = []
        items = list(context)
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            batch_items = items[start : start + self._batch_size] if items else []
            vectors.extend(self._batch(batch, purpose, conversation_id, batch_items))
        return vectors

    def _batch(
        self,
        texts: list[str],
        purpose: str,
        conversation_id: uuid.UUID | None,
        context: list[ContextItem],
    ) -> list[list[float]]:
        snapshot = LLMSnapshot(
            id=uuid.uuid4(),
            purpose=purpose,
            conversation_id=conversation_id,
            template_name=TEMPLATE,
            template_version=0,
            # Embeddings always run on premises (the OpenAI-compatible endpoint).
            provider=str(getattr(self._client, "provider", "openai_compatible")),
            model=self._client.model_name,
            endpoint=self._client.endpoint,
            params={"dimensions": self._client.dimensions},
            messages=[{"role": "input", "content": t} for t in texts],
            context=[c.to_dict() for c in context],
        )
        started = time.monotonic()
        try:
            result = self._client.embed(texts)
        except Exception as exc:
            snapshot.latency_ms = round((time.monotonic() - started) * 1000)
            snapshot.status = SnapshotStatus.ERROR
            snapshot.error = f"{type(exc).__name__}: {exc}"
            self._store.save(snapshot)
            raise
        snapshot.latency_ms = round((time.monotonic() - started) * 1000)
        snapshot.status = SnapshotStatus.OK
        snapshot.output = f"{len(result.vectors)} vectors x {self._client.dimensions}"
        snapshot.prompt_tokens = result.prompt_tokens
        self._store.save(snapshot)
        return result.vectors


@lru_cache
def get_embedding_gateway() -> EmbeddingGateway | None:
    """None with EMBEDDING_PROVIDER=none: callers index without vectors and search by
    keyword only."""
    s = get_settings()
    if s.embedding_provider == "none":
        return None
    sessions = get_sessionmaker()
    return EmbeddingGateway(
        OpenAICompatibleEmbeddings(s),
        PostgresSnapshotStore(sessions),
        s.embedding_batch_size,
        DatabaseAISwitch(sessions),
    )
