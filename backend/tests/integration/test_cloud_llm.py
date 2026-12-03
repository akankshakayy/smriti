"""The development-only cloud LLM (CLAUDE.md rule 1): a cloud client sends nothing
unless ENVIRONMENT=development and every meeting the call carries (its
conversation, and the meetings of its context items) is in
CLOUD_ALLOWED_RECORDINGS. Refusals are audited as denied, sends as exports, and
every snapshot records its provider. Q&A searches only allowed meetings.
Synthetic meetings only; the Claude Code process is never run."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.agent import builtin_tools
from smriti_backend.agent.builtin_tools import ConversationArgs, SearchArgs
from smriti_backend.agent.tools import ToolContext
from smriti_backend.audit.models import AuditAction, AuditLog, AuditOutcome
from smriti_backend.auth.models import User
from smriti_backend.context.assembler import Switches
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.llm import ContextItem, get_prompt
from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import (
    CloudGuard,
    CloudNotAllowedLLMError,
    LLMGateway,
    PostgresSnapshotStore,
)
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.llm.reply_schemas import reply_schema
from smriti_backend.llm.testing import fake_gateway
from smriti_backend.qa.agent import QAAgent, QAConfig
from smriti_backend.settings import Settings, get_settings

from .conftest import MakeActor, fake_embeddings
from .test_search import meeting

pytestmark = pytest.mark.integration


class FakeClaude:
    """Stands in for ClaudeCliChat: a cloud client that records what it was sent."""

    provider = "claude_cli"
    is_cloud = True
    supports_json_schema = True
    model_name = "sonnet"
    endpoint = "claude-cli:/usr/local/bin/claude"
    params: dict[str, Any] = {"max_turns": 4}

    def __init__(self) -> None:
        self.calls: list[tuple[list[Message], dict[str, Any] | None]] = []

    def complete_json(
        self, messages: list[Message], json_schema: dict[str, Any] | None = None
    ) -> ChatResult:
        self.calls.append((messages, json_schema))
        return ChatResult('{"summary": []}', 50, 5, "completed", model="claude-sonnet-5-5")


def settings_with(**values: Any) -> Settings:  # noqa: ANN401
    return get_settings().model_copy(update=values)


@pytest.fixture
def two_meetings(make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict[str, Any]:
    alice = make_actor("alice")
    allowed = meeting(sessions, alice, "Launch plan", 20, [("Speaker 1", "The launch moves")])
    other = meeting(sessions, alice, "Board", 21, [("Speaker 1", "The launch budget is secret")])
    with sessions() as db:
        seg = {
            cid: str(
                db.scalars(
                    select(TranscriptSegment.id).where(TranscriptSegment.conversation_id == cid)
                ).first()
            )
            for cid in (allowed, other)
        }
    return {"alice": alice, "allowed": allowed, "other": other, "seg": seg}


def gateway_for(
    sessions: sessionmaker[Session], settings: Settings
) -> tuple[LLMGateway, FakeClaude]:
    client = FakeClaude()
    return LLMGateway(
        client, PostgresSnapshotStore(sessions), None, CloudGuard(settings, sessions)
    ), client


def call(gateway: LLMGateway, **kwargs: Any) -> Any:  # noqa: ANN401
    prompt = get_prompt("summary.extract", 2).render(
        transcript="<lines/>", language="English", max_points="5"
    )
    return gateway.complete_json(prompt, purpose="summarize.extract", **kwargs)


def cloud_audit(db: Session, outcome: AuditOutcome) -> list[AuditLog]:
    return list(
        db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "cloud_provider", AuditLog.outcome == outcome
            )
        )
    )


def test_outside_development_nothing_is_sent(
    two_meetings: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    allowed = two_meetings["allowed"]
    gateway, client = gateway_for(
        sessions,
        settings_with(environment="pilot", cloud_allowed_recordings=frozenset({allowed})),
    )
    with pytest.raises(CloudNotAllowedLLMError, match="ENVIRONMENT=development"):
        call(gateway, conversation_id=allowed)
    assert client.calls == []
    with sessions() as db:
        sent = select(LLMSnapshot).where(LLMSnapshot.purpose == "summarize.extract")
        assert db.scalars(sent).all() == []
        [denied] = cloud_audit(db, AuditOutcome.DENIED)
        assert denied.action == AuditAction.EXPORT
        assert denied.details["provider"] == "claude_cli"
        assert denied.details["meeting_ids"] == [str(allowed)]


def test_only_allowed_meetings_reach_the_cloud(
    two_meetings: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    allowed, other, seg = two_meetings["allowed"], two_meetings["other"], two_meetings["seg"]
    gateway, client = gateway_for(
        sessions,
        settings_with(environment="development", cloud_allowed_recordings=frozenset({allowed})),
    )
    # A meeting not on the list, named directly or through a context item.
    with pytest.raises(CloudNotAllowedLLMError, match="CLOUD_ALLOWED_RECORDINGS"):
        call(gateway, conversation_id=other)
    with pytest.raises(CloudNotAllowedLLMError):
        call(gateway, context=[ContextItem("transcript_segment", seg[other], "S1")])
    with pytest.raises(CloudNotAllowedLLMError):  # one bad item spoils the call
        call(
            gateway,
            conversation_id=allowed,
            context=[ContextItem("search_chunk", f"{seg[allowed]},{seg[other]}", "C1")],
        )
    assert client.calls == []

    completion = call(
        gateway,
        conversation_id=allowed,
        context=[ContextItem("transcript_segment", seg[allowed], "S1")],
    )
    [(messages, schema)] = client.calls
    assert schema == reply_schema("summary.extract")
    assert messages[0]["role"] == "system"  # the registry's prompt, unchanged
    with sessions() as db:
        snap = db.get(LLMSnapshot, completion.snapshot_id)
        assert snap is not None
        assert snap.provider == "claude_cli"
        assert snap.model == "claude-sonnet-5-5"  # the exact model that answered
        assert snap.params["json_schema"] == schema
        [export] = cloud_audit(db, AuditOutcome.SUCCESS)
        assert export.details["meeting_ids"] == [str(allowed)]
        assert export.details["snapshot_id"] == str(completion.snapshot_id)
        assert len(cloud_audit(db, AuditOutcome.DENIED)) == 3


def test_a_call_without_meeting_content_may_go(
    two_meetings: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    # e.g. qa.plan: the question as typed, no meeting text.
    gateway, client = gateway_for(
        sessions, settings_with(environment="development", cloud_allowed_recordings=frozenset())
    )
    call(gateway, context=[ContextItem("glossary_term", str(uuid.uuid4()), "G1")])
    assert len(client.calls) == 1


def test_on_premises_snapshots_record_their_provider(sessions: sessionmaker[Session]) -> None:
    gateway, _, store = fake_gateway(['{"summary": []}'])
    prompt = get_prompt("summary.extract", 2).render(
        transcript="<lines/>", language="English", max_points="5"
    )
    gateway.complete_json(prompt, purpose="summarize.extract")
    assert store.snapshots[0].provider == "fake"
    assert "json_schema" not in store.snapshots[0].params  # only for providers that take one


@pytest.fixture
def cloud_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def use(allowed: set[uuid.UUID]) -> None:
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.setenv("LLM_PROVIDER", "claude_cli")
        monkeypatch.setenv("CLOUD_ALLOWED_RECORDINGS", ",".join(map(str, allowed)))
        get_settings.cache_clear()

    yield use  # type: ignore[misc]
    get_settings.cache_clear()


def test_qa_search_and_tools_see_only_allowed_meetings(
    two_meetings: dict[str, Any],
    sessions: sessionmaker[Session],
    cloud_env: Any,  # noqa: ANN401
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed, other = two_meetings["allowed"], two_meetings["other"]
    monkeypatch.setattr(builtin_tools, "_embeddings", lambda: fake_embeddings(sessions))

    def found() -> set[str]:
        with sessions() as db:
            user = db.get(User, two_meetings["alice"].id)
            hits = builtin_tools.search_transcripts(
                ToolContext(db, user), SearchArgs(query="launch")
            )
        return {h["conversation_id"] for h in hits}

    assert found() == {str(allowed), str(other)}  # on premises: everything she may see
    cloud_env({allowed})
    assert found() == {str(allowed)}  # the cloud LLM: only the allowed meeting
    with sessions() as db:
        user = db.get(User, two_meetings["alice"].id)
        ctx = ToolContext(db, user)
        assert builtin_tools.get_summary(ctx, ConversationArgs(conversation_id=other)) == {
            "found": False
        }

    # The Q&A agent limits its context to the same meetings.
    gateway, _ = gateway_for(sessions, get_settings())
    agent = QAAgent(sessions, gateway, None, QAConfig.from_settings(get_settings()))  # type: ignore[arg-type]
    scoped = agent._scoped(Switches())
    assert scoped.meetings == frozenset({allowed})
    assert scoped.allows_meeting(allowed) and not scoped.allows_meeting(other)
    on_prem, _, _ = fake_gateway()
    local = QAAgent(sessions, on_prem, None, QAConfig.from_settings(get_settings()))  # type: ignore[arg-type]
    assert local._scoped(Switches()).meetings is None


def test_the_app_shows_the_dev_only_badge(client: TestClient, make_actor: MakeActor) -> None:
    alice = make_actor("alice")
    assert client.get("/settings/ui", headers=alice.headers).json()["cloud_providers"] == []
    client.app.dependency_overrides[get_settings] = lambda: settings_with(  # type: ignore[attr-defined]
        environment="development", llm_provider="claude_cli"
    )
    body = client.get("/settings/ui", headers=alice.headers).json()
    assert body["cloud_providers"] == ["claude_cli"]


def test_meetings_from_the_approved_time_on_are_allowed_for_the_operator_only(
    two_meetings: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    from datetime import UTC, datetime, timedelta

    from smriti_backend.auth.service import create_local_user
    from smriti_backend.conversations.models import Conversation, MeetingType
    from smriti_backend.orgs.models import Organization

    allowed, other = two_meetings["allowed"], two_meetings["other"]
    since = datetime.now(UTC) - timedelta(hours=1)
    with sessions.begin() as db:
        db.get(Conversation, other).created_at = since - timedelta(days=1)  # type: ignore[union-attr]
        db.get(Conversation, allowed).created_at = since + timedelta(minutes=5)  # type: ignore[union-attr]
        acme = Organization(slug="acme", name="Acme")
        db.add(acme)
        db.flush()
        mallory = create_local_user(db, username="mallory", password="x" * 12,
                                    organization_id=acme.id)  # fmt: skip
        theirs = Conversation(title="Acme", owner_id=mallory.id, meeting_type=MeetingType.IN_ROOM)
        db.add(theirs)
        db.flush()
        theirs_id = theirs.id
    gateway, client = gateway_for(
        sessions, settings_with(environment="development", cloud_allowed_from=since)
    )
    call(gateway, conversation_id=allowed)  # created after: allowed
    with pytest.raises(CloudNotAllowedLLMError):
        call(gateway, conversation_id=other)  # created before: refused
    with pytest.raises(CloudNotAllowedLLMError):
        call(gateway, conversation_id=theirs_id)  # another organization: refused
    assert len(client.calls) == 1
    pilot, _ = gateway_for(sessions, settings_with(environment="pilot", cloud_allowed_from=since))
    with pytest.raises(CloudNotAllowedLLMError, match="ENVIRONMENT=development"):
        call(pilot, conversation_id=allowed)


def test_the_approved_time_needs_an_offset() -> None:
    with pytest.raises(ValueError, match="UTC offset"):
        Settings(cloud_allowed_from="2026-12-02T00:00:00")  # type: ignore[arg-type]
    assert Settings(cloud_allowed_from="").cloud_allowed_from is None  # type: ignore[arg-type]
