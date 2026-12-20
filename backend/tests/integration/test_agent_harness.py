"""The agent harness: traced runs whose steps link to LLM snapshots, tools that
never see beyond the acting user's permissions, kill switches that stop a tool
at once, and write tools that pause for a person's approval."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.agent import (
    REGISTRY,
    AgentSession,
    ApprovalError,
    RiskLevel,
    Tool,
    ToolRegistry,
    decide,
)
from smriti_backend.agent.models import (
    AgentRun,
    AgentStep,
    ApprovalStatus,
    RunStatus,
    StepKind,
    StepStatus,
    ToolApproval,
)
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.llm.client import LLMError
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.llm.prompts import RenderedPrompt
from smriti_backend.llm.testing import ScriptedChatClient
from smriti_backend.telemetry import EventType, TelemetryWriter, get_telemetry
from smriti_backend.telemetry.models import TelemetryEvent

from .conftest import Actor, MakeActor, fake_embeddings, index

pytestmark = pytest.mark.integration

PROMPT = RenderedPrompt("agent.test", 1, [{"role": "user", "content": "What was decided?"}])


class FailingClient(ScriptedChatClient):
    def complete_json(self, messages: list[dict[str, str]]) -> Any:  # noqa: ANN401
        raise LLMError("endpoint down")


def gateway(sessions: sessionmaker[Session], *replies: object) -> LLMGateway:
    return LLMGateway(ScriptedChatClient(replies), PostgresSnapshotStore(sessions))


def meeting(sessions: sessionmaker[Session], owner: Actor, *lines: str) -> uuid.UUID:
    with sessions.begin() as session:
        c = Conversation(
            title="Budget sync", owner_id=owner.id, meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )  # fmt: skip
        session.add(c)
        session.flush()
        t = Transcript(conversation_id=c.id, kind=TranscriptKind.RAW_ASR)
        session.add(t)
        session.flush()
        for i, text in enumerate(lines):
            session.add(
                TranscriptSegment(
                    conversation_id=c.id, transcript_id=t.id, source=TrackSource.MIC,
                    start_ms=i * 1000, end_ms=i * 1000 + 900, text=text,
                )
            )  # fmt: skip
        cid = c.id
    index(sessions, cid)  # searchable, as the worker's index stage would make it
    return cid


def steps(sessions: sessionmaker[Session], run_id: uuid.UUID) -> list[AgentStep]:
    with sessions() as session:
        return list(
            session.scalars(
                select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.position)
            )
        )


def load_user(sessions: sessionmaker[Session], actor: Actor) -> User:
    with sessions() as session:
        user = session.get(User, actor.id)
        assert user is not None
        return user


def title_of(sessions: sessionmaker[Session], cid: uuid.UUID) -> str:
    with sessions() as session:
        c = session.get(Conversation, cid)
        assert c is not None
        return c.title


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session]) -> None:
    """The search tool embeds queries: with deterministic fakes, never the server."""
    from smriti_backend.agent import builtin_tools

    monkeypatch.setattr(builtin_tools, "_embeddings", lambda: fake_embeddings(sessions))


@pytest.fixture
def writer(sessions: sessionmaker[Session]) -> TelemetryWriter:
    return TelemetryWriter(sessions, flush_seconds=3600)


@pytest.fixture
def api(client: TestClient, writer: TelemetryWriter) -> TestClient:
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    return client


# --- traces -------------------------------------------------------------------------


def test_trace_steps_link_to_their_snapshots(
    api: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, admin = make_actor("alice"), make_actor("root", Role.ADMIN)
    meeting(sessions, alice, "Budget is final at 4 lakh.")
    session = AgentSession.start(
        sessions, gateway(sessions, {"tool": "search_transcripts"}), user_id=alice.id,
        purpose="qa", goal="What is the budget?",
    )  # fmt: skip

    decision = session.complete(PROMPT, purpose="qa.step")
    result = session.call_tool("search_transcripts", {"query": "budget"}, decided_by=decision)
    session.finish()

    assert result.status == StepStatus.OK
    llm_step, tool_step = steps(sessions, session.run_id)
    assert (llm_step.kind, llm_step.snapshot_id) == (StepKind.LLM, decision.snapshot_id)
    assert (tool_step.kind, tool_step.tool_name, tool_step.snapshot_id) == (
        StepKind.TOOL, "search_transcripts", decision.snapshot_id,
    )  # fmt: skip
    assert tool_step.arguments == {"query": "budget"}
    assert tool_step.result_size and tool_step.result_size > 0
    assert tool_step.duration_ms >= 0
    with sessions() as db:
        snapshot = db.get(LLMSnapshot, decision.snapshot_id)  # a real row: the FK holds
        run = db.get(AgentRun, session.run_id)
    assert snapshot is not None and snapshot.template_name == "agent.test"
    assert run is not None and run.status == RunStatus.SUCCEEDED

    # The operator console shows the run, its steps in order, and their snapshots.
    detail = api.get(f"/admin/agent-runs/{session.run_id}", headers=admin.headers).json()
    assert [(s["position"], s["kind"], s["snapshot_id"]) for s in detail["steps"]] == [
        (0, "llm", str(decision.snapshot_id)), (1, "tool", str(decision.snapshot_id)),
    ]  # fmt: skip
    assert (
        api.get(f"/admin/snapshots/{decision.snapshot_id}", headers=admin.headers).status_code
        == 200
    )
    assert [r["id"] for r in api.get("/admin/agent-runs", headers=admin.headers).json()] == [
        str(session.run_id)
    ]
    assert api.get("/admin/agent-runs", headers=alice.headers).status_code == 403


def test_a_failed_llm_call_is_a_step_linked_to_its_error_snapshot(
    make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice = make_actor("alice")
    failing = LLMGateway(FailingClient(), PostgresSnapshotStore(sessions))
    session = AgentSession.start(sessions, failing, user_id=alice.id, purpose="qa")

    with pytest.raises(LLMError):
        session.complete(PROMPT, purpose="qa.step")

    [step] = steps(sessions, session.run_id)
    assert step.status == StepStatus.ERROR and "endpoint down" in (step.error or "")
    with sessions() as db:
        snapshot = db.get(LLMSnapshot, step.snapshot_id)
    assert snapshot is not None and snapshot.status == SnapshotStatus.ERROR


# --- permissions --------------------------------------------------------------------


def test_tools_never_return_data_outside_the_users_permissions(
    make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, bob = make_actor("alice"), make_actor("bob")
    mine = meeting(sessions, alice, "Our budget is 4 lakh.")
    theirs = meeting(sessions, bob, "Secret budget: 9 crore.")
    session = AgentSession.start(sessions, gateway(sessions), user_id=alice.id, purpose="qa")

    found = session.call_tool(
        "search_transcripts", {"query": "budget", "limit": 50}, decided_by=None
    )
    summary = session.call_tool("get_summary", {"conversation_id": str(theirs)}, decided_by=None)

    assert {r["conversation_id"] for r in found.result} == {str(mine)}
    assert all("crore" not in r["text"] for r in found.result)
    assert summary.result == {"found": False}  # bob's meeting: not even its existence

    # A write tool is no way around it either: approved, it still runs as alice.
    paused = session.call_tool(
        "rename_conversation", {"conversation_id": str(theirs), "title": "pwned"}, decided_by=None
    )
    approval = decide(sessions, paused.approval_id, load_user(sessions, alice), approve=True)  # type: ignore[arg-type]
    assert approval.status == ApprovalStatus.APPROVED
    assert "not found or not editable" in (approval.error or "")
    assert title_of(sessions, theirs) == "Budget sync"
    assert steps(sessions, session.run_id)[-1].status == StepStatus.ERROR


# --- kill switch --------------------------------------------------------------------


def test_a_disabled_tool_cannot_run(
    api: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, admin = make_actor("alice"), make_actor("root", Role.ADMIN)
    meeting(sessions, alice, "Budget is final.")
    session = AgentSession.start(sessions, gateway(sessions), user_id=alice.id, purpose="qa")

    off = api.patch(
        "/admin/tools/search_transcripts", json={"enabled": False}, headers=admin.headers
    )
    assert off.status_code == 200 and off.json()["enabled"] is False
    refused = session.call_tool("search_transcripts", {"query": "budget"}, decided_by=None)

    assert (refused.status, refused.result) == (StepStatus.REFUSED, None)
    assert "switched off" in (refused.error or "")
    with sessions() as db:  # the handler never ran: it would have audited a search
        assert db.scalars(select(AuditLog).where(AuditLog.resource_type == "search")).all() == []

    # Switched back on: works at the very next call.
    api.patch("/admin/tools/search_transcripts", json={"enabled": True}, headers=admin.headers)
    assert (
        session.call_tool("search_transcripts", {"query": "budget"}, decided_by=None).status
        == StepStatus.OK
    )

    # Switched off while an approval waits: approving it does not run it.
    cid = meeting(sessions, alice, "x")
    paused = session.call_tool(
        "rename_conversation", {"conversation_id": str(cid), "title": "New"}, decided_by=None
    )
    api.patch("/admin/tools/rename_conversation", json={"enabled": False}, headers=admin.headers)
    response = api.post(
        f"/approvals/{paused.approval_id}/decision",
        json={"decision": "approve"},
        headers=alice.headers,
    )
    assert response.status_code == 409 and "switched off" in response.json()["detail"]
    assert title_of(sessions, cid) == "Budget sync"


def test_only_admins_switch_tools_and_it_is_audited(
    api: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, admin = make_actor("alice"), make_actor("root", Role.ADMIN)

    assert (
        api.patch(
            "/admin/tools/get_summary", json={"enabled": False}, headers=alice.headers
        ).status_code
        == 403
    )
    assert (
        api.patch("/admin/tools/nope", json={"enabled": False}, headers=admin.headers).status_code
        == 404
    )
    listed = {t["name"]: t for t in api.get("/admin/tools", headers=admin.headers).json()}
    assert {n: (t["risk"], t["needs_approval"]) for n, t in listed.items()} == {
        "get_summary": ("read", False),
        "rename_conversation": ("write", True),
        "search_app_guide": ("read", False),
        "search_transcripts": ("read", False),
        # The assistant's tools (11.8): reads run, every change waits for the person.
        "find_meetings": ("read", False),
        "find_people": ("read", False),
        "list_action_points": ("read", False),
        "open_meeting": ("read", False),
        "open_page": ("read", False),
        "search_meetings": ("read", False),
        "setup_checklist": ("read", False),
        "close_action_point": ("write", True),
        "continue_recording": ("write", True),
        "create_action_point": ("write", True),
        "delete_meeting": ("write", True),
        "edit_action_point": ("write", True),
        "invite_member": ("write", True),
        "remind_voice_enrollment": ("write", True),
        "run_again": ("write", True),
        "set_member_role": ("write", True),
        "set_my_action_status": ("write", True),
        "share_meeting": ("write", True),
        "start_recording": ("write", True),
        "stop_recording": ("write", True),
        "update_my_settings": ("write", True),
        "update_organization": ("write", True),
    }
    assert listed["search_transcripts"]["parameters"]["properties"]["query"]["type"] == "string"
    api.patch("/admin/tools/get_summary", json={"enabled": False}, headers=admin.headers)
    with sessions() as db:
        [entry] = db.scalars(select(AuditLog).where(AuditLog.resource_type == "tool")).all()
    assert (entry.actor_user_id, entry.resource_id, entry.details) == (
        admin.id,
        "get_summary",
        {"enabled": False},
    )


# --- approvals ----------------------------------------------------------------------


def test_a_write_tool_pauses_for_approval_then_runs_edited(
    api: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session], writer: TelemetryWriter
) -> None:
    alice, bob = make_actor("alice"), make_actor("bob")
    cid = meeting(sessions, alice, "Budget sync notes")
    session = AgentSession.start(
        sessions, gateway(sessions, {"tool": "rename"}), user_id=alice.id, purpose="qa"
    )
    decision = session.complete(PROMPT, purpose="qa.step")

    paused = session.call_tool(
        "rename_conversation", {"conversation_id": str(cid), "title": "Budget"}, decided_by=decision
    )

    # Nothing ran: the call waits for a person, and the run is paused.
    assert paused.status == StepStatus.AWAITING_APPROVAL and paused.result is None
    assert title_of(sessions, cid) == "Budget sync"
    with sessions() as db:
        assert db.get(AgentRun, session.run_id).status == RunStatus.PAUSED  # type: ignore[union-attr]
    pending = api.get("/approvals", headers=alice.headers).json()
    assert [(a["id"], a["tool_name"], a["risk"]) for a in pending] == [
        (str(paused.approval_id), "rename_conversation", "write")
    ]
    assert api.get("/approvals", headers=bob.headers).json() == []
    # Only the person it acts for (or an admin) decides.
    other = api.post(
        f"/approvals/{paused.approval_id}/decision",
        json={"decision": "approve"},
        headers=bob.headers,
    )
    assert other.status_code == 404

    edited = {"conversation_id": str(cid), "title": "Budget sync: final"}
    response = api.post(
        f"/approvals/{paused.approval_id}/decision",
        json={"decision": "approve", "arguments": edited},
        headers=alice.headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["approved_arguments"]["title"]) == (
        "approved",
        "Budget sync: final",
    )
    assert body["arguments"]["title"] == "Budget"  # what the agent proposed is kept
    assert title_of(sessions, cid) == "Budget sync: final"
    trace = steps(sessions, session.run_id)
    assert [(s.kind, s.status) for s in trace] == [
        (StepKind.LLM, StepStatus.OK),
        (StepKind.TOOL, StepStatus.AWAITING_APPROVAL),
        (StepKind.TOOL, StepStatus.OK),
    ]
    assert (
        trace[2].snapshot_id == decision.snapshot_id and trace[2].approval_id == paused.approval_id
    )
    with sessions() as db:
        assert db.get(AgentRun, session.run_id).status == RunStatus.RUNNING  # type: ignore[union-attr]
    writer.flush()
    with sessions() as db:
        [event] = db.scalars(select(TelemetryEvent)).all()
    assert event.event_type == EventType.APPROVAL_DECIDED
    assert event.properties == {
        "tool": "rename_conversation",
        "risk": "write",
        "decision": "approved",
        "edited": True,
    }

    again = api.post(
        f"/approvals/{paused.approval_id}/decision",
        json={"decision": "reject"},
        headers=alice.headers,
    )
    assert again.status_code == 409


def test_a_rejected_write_never_runs(
    make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice = make_actor("alice")
    cid = meeting(sessions, alice, "x")
    session = AgentSession.start(sessions, gateway(sessions), user_id=alice.id, purpose="qa")
    paused = session.call_tool(
        "rename_conversation", {"conversation_id": str(cid), "title": "No"}, decided_by=None
    )

    approval = decide(sessions, paused.approval_id, load_user(sessions, alice), approve=False)  # type: ignore[arg-type]

    assert approval.status == ApprovalStatus.REJECTED
    assert title_of(sessions, cid) == "Budget sync"
    assert steps(sessions, session.run_id)[-1].status == StepStatus.REJECTED
    with pytest.raises(ApprovalError):
        decide(sessions, paused.approval_id, load_user(sessions, alice), approve=True)  # type: ignore[arg-type]


class Ping(BaseModel):
    to: str


def test_external_tools_pause_too_and_bad_calls_are_refused(
    make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice = make_actor("alice")
    sent: list[str] = []
    registry = ToolRegistry()
    registry.register(
        Tool("notify", "Send a message", Ping, RiskLevel.EXTERNAL, lambda _c, a: sent.append(a.to))
    )
    session = AgentSession.start(
        sessions, gateway(sessions), user_id=alice.id, purpose="qa", registry=registry
    )

    paused = session.call_tool("notify", {"to": "team"}, decided_by=None)
    unknown = session.call_tool("delete_everything", {}, decided_by=None)
    invalid = session.call_tool("notify", {"to": 7, "extra": True}, decided_by=None)

    assert paused.status == StepStatus.AWAITING_APPROVAL and sent == []
    assert (unknown.status, invalid.status) == (StepStatus.REFUSED, StepStatus.REFUSED)
    assert "unknown tool" in (unknown.error or "") and "invalid arguments" in (invalid.error or "")
    decide(
        sessions, paused.approval_id, load_user(sessions, alice), approve=True, registry=registry
    )  # type: ignore[arg-type]
    assert sent == ["team"]
    with sessions() as db:
        approval = db.get(ToolApproval, paused.approval_id)
    assert approval is not None and approval.risk == "external"


def test_the_registry_holds_the_built_in_tools() -> None:
    assert {t.name: t.risk for t in REGISTRY.all()} == {
        "get_summary": RiskLevel.READ,
        "rename_conversation": RiskLevel.WRITE,
        "search_app_guide": RiskLevel.READ,
        "search_transcripts": RiskLevel.READ,
        "find_meetings": RiskLevel.READ,
        "find_people": RiskLevel.READ,
        "list_action_points": RiskLevel.READ,
        "open_meeting": RiskLevel.READ,
        "open_page": RiskLevel.READ,
        "search_meetings": RiskLevel.READ,
        "setup_checklist": RiskLevel.READ,
        "close_action_point": RiskLevel.WRITE,
        "continue_recording": RiskLevel.WRITE,
        "create_action_point": RiskLevel.WRITE,
        "delete_meeting": RiskLevel.WRITE,
        "edit_action_point": RiskLevel.WRITE,
        "invite_member": RiskLevel.WRITE,
        "remind_voice_enrollment": RiskLevel.WRITE,
        "run_again": RiskLevel.WRITE,
        "set_member_role": RiskLevel.WRITE,
        "set_my_action_status": RiskLevel.WRITE,
        "share_meeting": RiskLevel.WRITE,
        "start_recording": RiskLevel.WRITE,
        "stop_recording": RiskLevel.WRITE,
        "update_my_settings": RiskLevel.WRITE,
        "update_organization": RiskLevel.WRITE,
    }
