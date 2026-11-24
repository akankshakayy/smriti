"""Fakes for tests: a scripted chat client and an in-memory snapshot store, so
code can run through the real gateway without an LLM or a database."""

import hashlib
import json
import math
from collections.abc import Sequence
from typing import Any

from smriti_backend.llm.client import ChatResult, EmbeddingResult, Message
from smriti_backend.llm.gateway import LLMGateway
from smriti_backend.llm.models import LLMSnapshot


class ScriptedChatClient:
    """Replies with the given replies in order (objects are sent as JSON)."""

    provider = "fake"
    is_cloud = False
    model_name = "fake-llm:test"
    endpoint = "http://fake-llm.local/v1"
    params: dict[str, Any] = {"temperature": 0.0}

    def __init__(self, replies: Sequence[object] = ()) -> None:
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls: list[list[Message]] = []

    def complete_json(self, messages: list[Message]) -> ChatResult:
        self.calls.append(messages)
        reply = self.replies[len(self.calls) - 1]
        return ChatResult(reply, prompt_tokens=100, completion_tokens=20, finish_reason="stop")


class MemorySnapshotStore:
    def __init__(self) -> None:
        self.snapshots: list[LLMSnapshot] = []

    def save(self, snapshot: LLMSnapshot) -> None:
        self.snapshots.append(snapshot)


def fake_gateway(
    replies: Sequence[object] = (),
) -> tuple[LLMGateway, ScriptedChatClient, MemorySnapshotStore]:
    client, store = ScriptedChatClient(replies), MemorySnapshotStore()
    return LLMGateway(client, store), client, store


class HashingEmbeddingClient:
    """Deterministic fake embeddings: words (by their cross-script keys) hashed into
    the vector, so texts sharing words are close. For tests only."""

    model_name = "fake-embedding:test"
    endpoint = "http://fake-embedding.local/v1"

    def __init__(self, dimensions: int = 1024) -> None:
        self.dimensions = dimensions
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> EmbeddingResult:
        from smriti_backend.textnorm import romanized

        self.calls.append(texts)
        vectors = []
        for text in texts:
            v = [0.0] * self.dimensions
            for word in romanized(text).split():
                h = int(hashlib.sha256(word.encode()).hexdigest(), 16)
                v[h % self.dimensions] += 1.0
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            vectors.append([x / norm for x in v])
        return EmbeddingResult(vectors, prompt_tokens=sum(len(t.split()) for t in texts))
