"""Per-step LLM routes (plan 10.25): a purpose can go to another provider or model
(e.g. a faster verifier) through the same gateway, recorded and guarded the same way."""

import uuid

import pytest

from smriti_backend import cloud
from smriti_backend.llm import get_prompt
from smriti_backend.llm.client import LLMConfigError, OpenAICompatibleChat
from smriti_backend.llm.gateway import CloudNotAllowedLLMError, LLMGateway
from smriti_backend.llm.routes import Route, client_for, parse_routes
from smriti_backend.llm.testing import MemorySnapshotStore, ScriptedChatClient
from smriti_backend.settings import Settings

PROMPT = get_prompt("summary.merge", 2).render(max_points="3", language="English", points="[P1] a")


def test_routes_are_parsed_longest_prefix_first() -> None:
    routes = parse_routes(
        " actions=ollama , actions.verify=claude_cli:haiku,summary.evaluate=vllm:m:7b"
    )
    assert routes == [
        Route("summary.evaluate", "vllm", "m:7b"),
        Route("actions.verify", "claude_cli", "haiku"),
        Route("actions", "ollama", None),
    ]
    assert parse_routes("") == []
    for bad in ("actions.verify", "actions.verify=openai:gpt", "=ollama"):
        with pytest.raises(LLMConfigError):
            parse_routes(bad)


def test_a_route_gets_its_own_client_and_model() -> None:
    settings = Settings(llm_model="big", llm_provider="ollama", environment="development")
    fast = client_for(settings, "ollama", "small")
    assert isinstance(fast, OpenAICompatibleChat)
    assert (fast.provider, fast.model_name) == ("ollama", "small")
    claude = client_for(settings, "claude_cli", "haiku")
    assert (claude.provider, claude.model_name, claude.is_cloud) == ("claude_cli", "haiku", True)


class Fast(ScriptedChatClient):
    provider = "ollama"
    model_name = "fast-model"


class CloudClient(ScriptedChatClient):
    provider = "claude_cli"
    is_cloud = True


def test_the_gateway_sends_each_purpose_to_its_route_and_records_it() -> None:
    default, fast = ScriptedChatClient(["{}"]), Fast(["{}", "{}"])
    store = MemorySnapshotStore()
    gateway = LLMGateway(
        default, store, routes=[("actions.verify", fast), ("summary.evaluate", fast)]
    )

    gateway.complete_json(PROMPT, purpose="summarize.extract")
    gateway.complete_json(PROMPT, purpose="actions.verify")
    gateway.complete_json(PROMPT, purpose="summary.evaluate")

    assert (len(default.calls), len(fast.calls)) == (1, 2)
    assert [(s.purpose, s.provider, s.model) for s in store.snapshots] == [
        ("summarize.extract", "fake", "fake-llm:test"),
        ("actions.verify", "ollama", "fast-model"),
        ("summary.evaluate", "ollama", "fast-model"),
    ]


def test_a_cloud_route_without_the_guard_sends_nothing() -> None:
    """Rule 1 holds per route: an on-prem default does not let a cloud route through."""
    route = CloudClient(["{}"])
    gateway = LLMGateway(ScriptedChatClient(["{}"]), MemorySnapshotStore(), routes=[("qa", route)])
    with pytest.raises(CloudNotAllowedLLMError):
        gateway.complete_json(PROMPT, purpose="qa.answer", conversation_id=uuid.uuid4())
    assert route.calls == []


def test_a_cloud_route_counts_as_cloud_llm_use() -> None:
    settings = Settings(
        llm_provider="ollama",
        llm_routes="actions.verify=claude_cli:haiku",
        environment="development",
    )
    assert cloud.llm_is_cloud(settings)
    assert cloud.active_cloud_providers(settings)[0] == "claude_cli"
    assert not cloud.llm_is_cloud(Settings(llm_provider="ollama", llm_routes="qa=vllm"))
    with pytest.raises(ValueError, match="LLM_ROUTES"):
        Settings(llm_routes="qa=claude_cli", environment="production")


class Guard:
    """Allows only the meetings it was given (no database)."""

    def __init__(self, allowed: set[uuid.UUID]) -> None:
        self.allowed = allowed
        self.checked: list[str] = []

    def meetings(self, conversation_id: uuid.UUID | None, context: object) -> set[uuid.UUID]:
        return {conversation_id} if conversation_id else set()

    def allows(self, meetings: set[uuid.UUID]) -> bool:
        return meetings <= self.allowed

    def check(self, provider: str, purpose: str, meetings: set[uuid.UUID]) -> None:
        self.checked.append(purpose)
        if not self.allows(meetings):
            raise CloudNotAllowedLLMError("not allowed")

    def audit_export(self, *args: object) -> None: ...


class Relay(ScriptedChatClient):
    provider = "ollama_relay"
    model_name = "qwen2.5:7b"
    conversation_id: uuid.UUID | None = None
    purpose = ""


def test_meetings_off_the_allow_list_go_to_the_onprem_llm() -> None:
    """10.24: Claude for allowed meetings, the on-prem relay for the rest, never refused."""
    allowed, other = uuid.uuid4(), uuid.uuid4()
    claude, relay, store = CloudClient(["{}"]), Relay(["{}"]), MemorySnapshotStore()
    guard = Guard({allowed})
    gateway = LLMGateway(claude, store, guard=guard, onprem=relay)  # type: ignore[arg-type]

    gateway.complete_json(PROMPT, purpose="summarize.extract", conversation_id=allowed)
    gateway.complete_json(PROMPT, purpose="summarize.extract", conversation_id=other)

    assert (len(claude.calls), len(relay.calls)) == (1, 1)
    assert [s.provider for s in store.snapshots] == ["claude_cli", "ollama_relay"]
    assert (relay.conversation_id, relay.purpose) == (other, "summarize.extract")
    assert gateway.model_for("summarize.extract", other) == "qwen2.5:7b"
    assert gateway.model_for("summarize.extract", allowed) == claude.model_name
    # Without an on-prem LLM the refusal stands (rule 1, fail closed).
    strict = LLMGateway(CloudClient(["{}"]), MemorySnapshotStore(), guard=Guard(set()))  # type: ignore[arg-type]
    with pytest.raises(CloudNotAllowedLLMError):
        strict.complete_json(PROMPT, purpose="qa.answer", conversation_id=other)


def test_with_an_onprem_llm_qa_is_not_limited_to_allowed_meetings() -> None:
    s = Settings(llm_provider="claude_cli", llm_onprem_provider="ollama_relay",
                 environment="development")  # fmt: skip
    assert cloud.llm_cloud_scope(s, None) is None  # type: ignore[arg-type]
    assert parse_routes("qa=ollama_relay") == [Route("qa", "ollama_relay", None)]


def test_a_claude_model_per_stage_becomes_a_route_ahead_of_llm_routes() -> None:
    """LLM_CLAUDE_MODEL_<STAGE> (plan 10.34): a smaller model for the checkers, the
    main model for writing; an entry for the same purpose in LLM_ROUTES is replaced."""
    settings = Settings(
        environment="development",
        llm_provider="claude_cli",
        llm_routes="summary.evaluate=claude_cli:sonnet,qa.=ollama",
        llm_claude_model_summary_evaluate="haiku",
        llm_claude_model_actions_verify=" haiku ",
    )
    assert parse_routes(settings.llm_routes) == [
        Route("summary.evaluate", "claude_cli", "haiku"),
        Route("actions.verify", "claude_cli", "haiku"),
        Route("qa.", "ollama", None),
    ]
    assert Settings(environment="development").llm_routes == ""
    with pytest.raises(ValueError, match="rule 1"):
        Settings(environment="production", llm_claude_model_actions_verify="haiku")
