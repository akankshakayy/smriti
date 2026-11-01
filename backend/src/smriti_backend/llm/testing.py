"""Fakes for tests: a scripted chat client and an in-memory snapshot store, so
code can run through the real gateway without an LLM or a database."""

import json
from collections.abc import Sequence
from typing import Any

from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import LLMGateway
from smriti_backend.llm.models import LLMSnapshot


class ScriptedChatClient:
    """Replies with the given replies in order (objects are sent as JSON)."""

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
