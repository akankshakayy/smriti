"""Plan task 6.5: per-run caps on steps, wall-clock time and tokens, and a per-user
rate limit, all from config; a run that hits one stops with a clear status."""

import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.agent import AgentLimits, AgentSession, AgentStopped, builtin_tools
from smriti_backend.agent.models import AgentRun, RunStatus
from smriti_backend.context.assembler import Assembler, Budgets
from smriti_backend.context.tokens import EstimatingCounter
from smriti_backend.llm import get_prompt
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.testing import ScriptedChatClient
from smriti_backend.qa.agent import QAAgent, QAConfig
from smriti_backend.qa.service import run_question
from smriti_backend.settings import Settings, get_settings
from smriti_backend.telemetry import TelemetryWriter, get_telemetry

from .conftest import MakeActor, fake_embeddings
from .test_qa import PromptAwareClient, answer_launch, plan_dmt, support_all
from .test_search import meeting

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session]) -> None:
    monkeypatch.setattr(builtin_tools, "_embeddings", lambda: fake_embeddings(sessions))


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    writer = TelemetryWriter(sessions, flush_seconds=3600)
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    alice = make_actor("alice")
    cid = meeting(
        sessions, alice, "Launch plan", 28, [("Speaker 1", "The DMT launch moves to March")]
    )
    return {"alice": alice, "cid": cid}


def run_of(sessions: sessionmaker[Session], run_id: uuid.UUID) -> AgentRun:
    with sessions() as db:
        run = db.get(AgentRun, run_id)
        assert run is not None
        return run


def prompt() -> object:
    return get_prompt("qa.verify", 1).render(question="q", claims="<claim/>")


def test_the_step_cap_stops_the_run(world: dict, sessions: sessionmaker[Session]) -> None:
    gateway = LLMGateway(ScriptedChatClient(["{}"] * 5), PostgresSnapshotStore(sessions))
    session = AgentSession.start(
        sessions, gateway, user_id=world["alice"].id, purpose="qa", limits=AgentLimits(max_steps=2)
    )
    session.complete(prompt(), purpose="t")  # type: ignore[arg-type]
    session.call_tool("get_summary", {"conversation_id": str(world["cid"])}, decided_by=None)
    with pytest.raises(AgentStopped, match="too many steps"):
        session.complete(prompt(), purpose="t")  # type: ignore[arg-type]
    run = run_of(sessions, session.run_id)
    assert (run.status, run.stop_reason) == (RunStatus.STOPPED, "max_steps")
    assert run.error == "stopped: the run took too many steps"


def test_the_token_cap_stops_the_run(world: dict, sessions: sessionmaker[Session]) -> None:
    # The fake LLM reports 100 + 20 tokens per call.
    gateway = LLMGateway(ScriptedChatClient(["{}"] * 5), PostgresSnapshotStore(sessions))
    session = AgentSession.start(
        sessions,
        gateway,
        user_id=world["alice"].id,
        purpose="qa",
        limits=AgentLimits(max_tokens=200),
    )
    session.complete(prompt(), purpose="t")  # type: ignore[arg-type]
    with pytest.raises(AgentStopped, match="too many tokens"):
        session.complete(prompt(), purpose="t")  # type: ignore[arg-type]
    assert session.tokens == 240
    assert run_of(sessions, session.run_id).stop_reason == "max_tokens"


def test_the_time_cap_stops_the_run(world: dict, sessions: sessionmaker[Session]) -> None:
    gateway = LLMGateway(ScriptedChatClient(["{}"] * 5), PostgresSnapshotStore(sessions))
    session = AgentSession.start(
        sessions, gateway, user_id=world["alice"].id, purpose="qa",
        limits=AgentLimits(max_seconds=0.000001),
    )  # fmt: skip
    with pytest.raises(AgentStopped, match="took too long"):
        session.complete(prompt(), purpose="t")  # type: ignore[arg-type]
    assert run_of(sessions, session.run_id).stop_reason == "max_seconds"


def test_the_per_user_rate_is_enforced(world: dict, sessions: sessionmaker[Session]) -> None:
    gateway = LLMGateway(ScriptedChatClient([]), PostgresSnapshotStore(sessions))
    limits = AgentLimits(runs_per_user_per_hour=2)
    for _ in range(2):
        AgentSession.start(
            sessions, gateway, user_id=world["alice"].id, purpose="qa", limits=limits
        )
    with pytest.raises(AgentStopped, match="too many requests") as stopped:
        AgentSession.start(
            sessions, gateway, user_id=world["alice"].id, purpose="qa", limits=limits
        )
    assert stopped.value.reason.value == "rate_limited"
    with sessions() as db:
        runs = db.query(AgentRun).filter(AgentRun.status == RunStatus.STOPPED).all()
    assert [r.stop_reason for r in runs] == ["rate_limited"]


def test_a_question_that_hits_a_limit_stops_with_a_clear_status(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice = world["alice"]
    asked = client.post(
        "/questions", json={"question": "When is the DMT launch?"}, headers=alice.headers
    ).json()
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    agent = QAAgent(
        sessions,
        LLMGateway(llm, PostgresSnapshotStore(sessions)),
        Assembler(EstimatingCounter(), Budgets(600, 1000, 10000)),
        QAConfig(),
        today=lambda: date(2026, 11, 22),
        limits=AgentLimits(max_steps=3),  # plan + 2 searches, then the cap
    )
    run_question(uuid.UUID(asked["id"]), sessions, agent)
    got = client.get(f"/questions/{asked['id']}", headers=alice.headers).json()
    assert got["status"] == "stopped" and got["error"] == "stopped: the run took too many steps"
    assert got["claims"] == []
    assert [kind for kind, _ in llm.calls] == ["plan"]


def test_the_defaults_come_from_config_and_questions_are_rate_limited(
    client: TestClient, world: dict
) -> None:
    # The limits are whatever config says (.env may raise AGENT_MAX_SECONDS on a CPU
    # server); the code defaults are the plan's 8 steps and 120 s.
    configured = get_settings()
    limits = AgentLimits.from_settings()
    assert (limits.max_steps, limits.max_seconds, limits.max_tokens) == (
        configured.agent_max_steps,
        configured.agent_max_seconds,
        configured.agent_max_tokens,
    )
    fields = Settings.model_fields
    assert (fields["agent_max_steps"].default, fields["agent_max_seconds"].default) == (8, 120.0)
    client.app.dependency_overrides[get_settings] = lambda: Settings(  # type: ignore[attr-defined]
        agent_runs_per_user_per_hour=1
    )
    body = {"question": "When is the DMT launch?"}
    assert client.post("/questions", json=body, headers=world["alice"].headers).status_code == 202
    over = client.post("/questions", json=body, headers=world["alice"].headers)
    assert over.status_code == 429 and "too many questions" in over.json()["detail"]
