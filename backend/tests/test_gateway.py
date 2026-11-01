"""The LLM gateway records a snapshot of every call, success or failure."""

import uuid

import pytest

from smriti_backend.llm import ContextItem, LLMError, get_prompt
from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import LLMGateway
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.llm.testing import MemorySnapshotStore, ScriptedChatClient, fake_gateway

PROMPT = get_prompt("summary.merge", 2).render(max_points="3", language="English", points="[P1] a")


def test_success_is_recorded_with_everything_needed_to_replay_it() -> None:
    gateway, client, store = fake_gateway(['{"summary": []}'])
    conversation_id = uuid.uuid4()
    context = [
        ContextItem("transcript_segment", "seg-1", "S1"),
        ContextItem("doc", "c9", None, 0.82),
    ]

    completion = gateway.complete_json(
        PROMPT, purpose="summarize.merge", conversation_id=conversation_id, context=context
    )

    assert completion.text == '{"summary": []}'
    (snapshot,) = store.snapshots
    assert snapshot.id == completion.snapshot_id
    assert client.calls == [PROMPT.messages]
    assert snapshot.messages == PROMPT.messages
    assert (snapshot.template_name, snapshot.template_version) == ("summary.merge", 2)
    assert (snapshot.purpose, snapshot.conversation_id) == ("summarize.merge", conversation_id)
    assert (snapshot.model, snapshot.endpoint) == (client.model_name, client.endpoint)
    assert snapshot.params == client.params
    assert snapshot.context == [
        {"source": "transcript_segment", "id": "seg-1", "ref": "S1", "score": None},
        {"source": "doc", "id": "c9", "ref": None, "score": 0.82},
    ]
    assert (snapshot.prompt_tokens, snapshot.completion_tokens) == (100, 20)
    assert snapshot.latency_ms >= 0
    assert (snapshot.status, snapshot.output, snapshot.error) == (
        SnapshotStatus.OK, '{"summary": []}', None,
    )  # fmt: skip


class FailingClient(ScriptedChatClient):
    def complete_json(self, messages: list[Message]) -> ChatResult:
        raise LLMError("endpoint down")


def test_failure_is_recorded_then_raised() -> None:
    store = MemorySnapshotStore()
    gateway = LLMGateway(FailingClient(), store)

    with pytest.raises(LLMError, match="endpoint down"):
        gateway.complete_json(PROMPT, purpose="summarize.merge")

    (snapshot,) = store.snapshots
    assert snapshot.status == SnapshotStatus.ERROR
    assert snapshot.error == "LLMError: endpoint down"
    assert snapshot.output is None


class BrokenStore:
    def save(self, snapshot: LLMSnapshot) -> None:
        raise RuntimeError("database went away")


def test_no_unrecorded_calls() -> None:
    gateway = LLMGateway(ScriptedChatClient(["{}"]), BrokenStore())
    with pytest.raises(RuntimeError):
        gateway.complete_json(PROMPT, purpose="summarize.merge")
