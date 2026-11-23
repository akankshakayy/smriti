"""Plan task 3.5.1 (follow-up): the admin API returns no meeting text by default.
Snapshots, telemetry events, agent runs and tool approvals show metadata only; a
row is shown in full only with an active break-glass grant on its conversation
(audited as break_glass_read); rows with no conversation stay redacted. An admin
deciding someone else's tool approval gets the decision, never the result.
Synthetic meetings only."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import BreakGlassGrant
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
from smriti_backend.auth.models import Role
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.telemetry import EventType, TelemetryWriter, get_telemetry
from smriti_backend.telemetry.models import TelemetryEvent

from .conftest import MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration

SECRET = "zanzibar acquisition"
REASON = "Debugging a wrong summary the owner reported"


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    writer = TelemetryWriter(sessions, flush_seconds=3600)
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    alice, root = make_actor("alice"), make_actor("root", Role.ADMIN)
    cid = meeting(sessions, alice, "Board", 20, [("Speaker 1", f"The {SECRET} closes soon")])
    ids = {k: uuid.uuid4() for k in ("snap", "loose", "event", "run", "step", "approval")}
    with sessions.begin() as db:
        common = dict(
            purpose="summarize.extract", template_name="summary.extract", template_version=2,
            provider="ollama", model="qwen2.5:7b", endpoint="http://llm.local/v1",
            params={}, context=[],
            prompt_tokens=120, completion_tokens=30, latency_ms=900,
        )  # fmt: skip
        db.add(
            LLMSnapshot(
                id=ids["snap"], conversation_id=cid, messages=[{"role": "user", "content": SECRET}],
                status=SnapshotStatus.ERROR, output=SECRET, error=f"LLMError: {SECRET}", **common,
            )
        )  # fmt: skip
        db.add(
            LLMSnapshot(
                id=ids["loose"], conversation_id=None,
                messages=[{"role": "user", "content": SECRET}], status=SnapshotStatus.OK,
                output=SECRET, **common,
            )
        )  # fmt: skip
        db.add(
            TelemetryEvent(
                id=ids["event"], event_type=EventType.TRANSCRIPT_EDITED, user_id=alice.id,
                conversation_id=cid, occurred_at=datetime.now(UTC), before_text=SECRET,
                after_text=SECRET + " (fixed)", edit_distance=8, properties={"note": SECRET},
            )
        )  # fmt: skip
        db.add(
            AgentRun(
                id=ids["run"], user_id=alice.id, conversation_id=cid, purpose="qa",
                goal=f"What about the {SECRET}?", status=RunStatus.FAILED,
                error=f"QAOutputError: LLM reply is not JSON: {SECRET}",
            )
        )  # fmt: skip
        db.flush()
        db.add(
            AgentStep(
                id=ids["step"], run_id=ids["run"], position=0, kind=StepKind.TOOL,
                tool_name="search_transcripts", arguments={"query": SECRET}, duration_ms=5,
                status=StepStatus.OK, result_size=10,
            )
        )  # fmt: skip
        db.add(
            ToolApproval(
                id=ids["approval"], run_id=ids["run"], tool_name="rename_conversation",
                risk="write", arguments={"conversation_id": str(cid), "title": SECRET},
                requested_for=alice.id, status=ApprovalStatus.PENDING,
            )
        )  # fmt: skip
    return {"alice": alice, "root": root, "cid": cid, **ids}


def admin_texts(client: TestClient, world: dict) -> dict[str, str]:
    h = world["root"].headers
    urls = {
        "snapshot": f"/admin/snapshots/{world['snap']}",
        "events": "/admin/events",
        "event": f"/admin/events/{world['event']}",
        "runs": "/admin/agent-runs",
        "run": f"/admin/agent-runs/{world['run']}",
        "approvals": "/admin/approvals",
    }
    out = {}
    for name, url in urls.items():
        response = client.get(url, headers=h)
        assert response.status_code == 200, (name, response.text)
        out[name] = response.text
    return out


def grant(client: TestClient, world: dict) -> dict:
    response = client.post(
        "/admin/break-glass",
        json={"conversation_id": str(world["cid"]), "reason": REASON},
        headers=world["root"].headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_admin_endpoints_return_metadata_only_by_default(client: TestClient, world: dict) -> None:
    for name, body in admin_texts(client, world).items():
        assert SECRET not in body, name
    h = world["root"].headers
    snap = client.get(f"/admin/snapshots/{world['snap']}", headers=h).json()
    assert snap["messages"] == "[redacted]" and snap["output"] == "[redacted]"
    assert snap["error"] == "LLMError" and snap["redacted"] is True
    assert (snap["model"], snap["template_version"], snap["prompt_tokens"]) == (
        "qwen2.5:7b",
        2,
        120,
    )
    assert (snap["messages_chars"], snap["output_chars"]) == (len(SECRET), len(SECRET))
    event = client.get(f"/admin/events/{world['event']}", headers=h).json()
    assert (event["before_text"], event["after_text"]) == ("[redacted]", "[redacted]")
    assert (event["edit_distance"], event["before_chars"]) == (8, len(SECRET))
    assert event["properties"] == {"note": "[redacted]"}
    run = client.get(f"/admin/agent-runs/{world['run']}", headers=h).json()
    assert run["goal"] == "[redacted]" and run["error"] == "QAOutputError"
    assert run["steps"][0]["arguments"] == "[redacted]" and run["steps"][0]["result_size"] == 10
    [approval] = client.get("/admin/approvals", headers=h).json()
    assert approval["arguments"] == "[redacted]" and approval["tool_name"] == "rename_conversation"


def test_full_content_only_with_a_grant_and_audited(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    g = grant(client, world)
    texts = admin_texts(client, world)
    for name in ("snapshot", "event", "run", "approvals", "events", "runs"):
        assert SECRET in texts[name], name
    h = world["root"].headers
    snap = client.get(f"/admin/snapshots/{world['snap']}", headers=h).json()
    assert snap["messages"] == [{"role": "user", "content": SECRET}] and not snap["redacted"]
    assert snap["error"] == f"LLMError: {SECRET}"
    # A snapshot with no conversation stays redacted: no grant can cover it.
    loose = client.get(f"/admin/snapshots/{world['loose']}", headers=h).json()
    assert loose["messages"] == "[redacted]" and SECRET not in json.dumps(loose)
    with sessions() as db:
        reads = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "break_glass_read")
        ).all()
    vias = {e.details["via"] for e in reads}
    assert {"admin snapshot", "admin event", "admin agent run", "admin approvals"} <= vias
    assert {e.details["grant_id"] for e in reads} == {g["id"]}
    assert {e.resource_id for e in reads} == {str(world["cid"])}

    # Expired: redacted again.
    with sessions.begin() as db:
        db.execute(
            update(BreakGlassGrant).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    for name, body in admin_texts(client, world).items():
        assert SECRET not in body, name


def test_an_admin_deciding_someone_elses_approval_gets_no_result(
    client: TestClient, world: dict
) -> None:
    decided = client.post(
        f"/approvals/{world['approval']}/decision",
        json={"decision": "approve"},
        headers=world["root"].headers,
    )
    assert decided.status_code == 200, decided.text
    body = decided.json()
    assert body["status"] == "approved" and body["redacted"] is True
    assert body["arguments"] == body["approved_arguments"] == body["result"] == "[redacted]"
    assert SECRET not in decided.text
    # The tool did run, as alice: she sees her own call in full.
    [mine] = client.get(
        "/approvals", params={"approval_status": "approved"}, headers=world["alice"].headers
    ).json()
    assert mine["result"]["title"] == SECRET and mine["redacted"] is False
