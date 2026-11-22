"""Plan task 6.6: one admin setting stops every LLM and embedding call and every
agent run at once; audited. Synthetic meetings only."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.agent import AgentSession, AgentStopped, builtin_tools
from smriti_backend.agent.models import AgentRun, RunStatus
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.jobs import PostgresJobQueue
from smriti_backend.killswitch.service import AI_STAGES
from smriti_backend.llm import AIDisabledError, get_prompt
from smriti_backend.llm.embeddings import EmbeddingGateway
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.llm.switch import DatabaseAISwitch
from smriti_backend.llm.testing import HashingEmbeddingClient, ScriptedChatClient
from smriti_backend.qa.agent import QAAgent, QAConfig
from smriti_backend.qa.models import Question, QuestionStatus
from smriti_backend.qa.service import run_question
from smriti_backend.search.service import Mode, search
from smriti_backend.telemetry import TelemetryWriter, get_telemetry

from .conftest import Actor, MakeActor, fake_embeddings
from .test_qa import PromptAwareClient, answer_launch, support_all
from .test_search import meeting

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session]) -> None:
    monkeypatch.setattr(builtin_tools, "_embeddings", lambda: fake_embeddings(sessions))


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    writer = TelemetryWriter(sessions, flush_seconds=3600)
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    alice, root = make_actor("alice"), make_actor("root", Role.ADMIN)
    cid = meeting(
        sessions, alice, "Launch plan", 28, [("Speaker 1", "The DMT launch moves to March")]
    )
    return {"alice": alice, "root": root, "cid": cid}


def switch(client: TestClient, admin: Actor, enabled: bool, reason: str = "incident drill") -> dict:
    response = client.put(
        "/admin/ai", json={"enabled": enabled, "reason": reason}, headers=admin.headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_admins_switch_ai_off_and_on_and_it_is_audited(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    root, alice = world["root"], world["alice"]
    assert client.get("/admin/ai", headers=root.headers).json()["enabled"] is True
    assert (
        client.put(
            "/admin/ai", json={"enabled": False, "reason": "incident"}, headers=alice.headers
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/admin/ai", json={"enabled": False, "reason": "x"}, headers=root.headers
        ).status_code
        == 422
    )
    off = switch(client, root, False, "LLM leaking text, incident 42")
    assert off["enabled"] is False and off["reason"] == "LLM leaking text, incident 42"
    assert off["updated_by"] == str(root.id)
    assert switch(client, root, True, "incident 42 fixed")["enabled"] is True
    with sessions() as db:
        changes = db.scalars(
            select(AuditLog)
            .where(AuditLog.resource_type == "ai_switch", AuditLog.action == "edit")
            .order_by(AuditLog.id)
        ).all()
    assert [(c.details["enabled"], c.details["reason"]) for c in changes] == [
        ({"from": True, "to": False}, "LLM leaking text, incident 42"),
        ({"from": False, "to": True}, "incident 42 fixed"),
    ]


def test_no_llm_or_embedding_call_goes_out_while_ai_is_off(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    chat = ScriptedChatClient(['{"ok": true}'])
    gateway = LLMGateway(chat, PostgresSnapshotStore(sessions), DatabaseAISwitch(sessions))
    embedder = HashingEmbeddingClient()
    embeddings = EmbeddingGateway(
        embedder, PostgresSnapshotStore(sessions), switch=DatabaseAISwitch(sessions)
    )
    prompt = get_prompt("qa.verify", 1).render(question="q", claims="<claim/>")
    switch(client, world["root"], False)

    with pytest.raises(AIDisabledError):
        gateway.complete_json(prompt, purpose="test")
    with pytest.raises(AIDisabledError):
        embeddings.embed(["DMT launch"], purpose="test")
    assert chat.calls == [] and embedder.calls == []
    with sessions() as db:
        assert not db.scalars(select(LLMSnapshot).where(LLMSnapshot.purpose == "test")).all()
        # Search keeps working by keyword, and says why.
        from smriti_backend.auth.models import User

        alice = db.get(User, world["alice"].id)
        found = search(db, alice, "DMT launch", embeddings=embeddings)
        assert found.mode == Mode.KEYWORD and "switched off" in (found.note or "")
        assert {h.chunk.conversation_id for h in found.hits} == {world["cid"]}

    switch(client, world["root"], True)
    assert gateway.complete_json(prompt, purpose="test").text == '{"ok": true}'


def test_agent_runs_cannot_start_and_running_ones_stop(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    gateway = LLMGateway(ScriptedChatClient([]), PostgresSnapshotStore(sessions))
    session = AgentSession.start(sessions, gateway, user_id=world["alice"].id, purpose="qa")
    switch(client, world["root"], False)

    with pytest.raises(AgentStopped) as stopped:
        session.call_tool("get_summary", {"conversation_id": str(world["cid"])}, decided_by=None)
    assert "switched off" in str(stopped.value)
    session.finish()  # does not overwrite the stop
    with sessions() as db:
        run = db.get(AgentRun, session.run_id)
        assert run is not None and run.status == RunStatus.STOPPED
        assert run.stop_reason == "ai_disabled" and "switched off" in (run.error or "")
    with pytest.raises(AIDisabledError):
        AgentSession.start(sessions, gateway, user_id=world["alice"].id, purpose="qa")


def test_questions_are_refused_and_a_running_one_stops_with_a_clear_status(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice, root = world["alice"], world["root"]
    asked = client.post(
        "/questions", json={"question": "When is the DMT launch?"}, headers=alice.headers
    ).json()

    def plan_then_switch_off(_: str) -> object:
        switch(client, root, False)  # an admin pulls the switch mid-run
        return {"searches": []}

    llm = PromptAwareClient(plan_then_switch_off, answer_launch, support_all)
    gateway = LLMGateway(llm, PostgresSnapshotStore(sessions), DatabaseAISwitch(sessions))
    from smriti_backend.context.assembler import Assembler, Budgets
    from smriti_backend.context.tokens import EstimatingCounter

    agent = QAAgent(
        sessions, gateway, Assembler(EstimatingCounter(), Budgets(600, 1000, 10000)), QAConfig()
    )
    run_question(uuid.UUID(asked["id"]), sessions, agent)

    got = client.get(f"/questions/{asked['id']}", headers=alice.headers).json()
    assert got["status"] == "stopped" and "switched off" in got["error"]
    assert [kind for kind, _ in llm.calls] == ["plan"]  # nothing after the switch
    response = client.post("/questions", json={"question": "Anything new?"}, headers=alice.headers)
    assert response.status_code == 503
    with sessions() as db:
        assert db.get(Question, uuid.UUID(asked["id"])).status == QuestionStatus.STOPPED  # type: ignore[union-attr]


def test_the_worker_leaves_ai_stages_waiting(world: dict, sessions: sessionmaker[Session]) -> None:
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    summarize = queue.enqueue("summarize", {"conversation_id": str(world["cid"])})
    transcribe = queue.enqueue("transcribe", {"conversation_id": str(world["cid"])})

    claimed = queue.claim_next(AI_STAGES)
    assert claimed is not None and claimed.id == transcribe
    assert queue.claim_next(AI_STAGES) is None  # summarize waits, not failed
    resumed = queue.claim_next()
    assert resumed is not None and resumed.id == summarize
