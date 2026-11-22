"""Plan tasks 3.5.1 and 3.5.2: admins cannot read meeting content by default;
break-glass gives one admin read-only access to one conversation, with a written
reason, for a limited time; grants and every read through them are audited, and
expired or revoked grants stop working by themselves. Synthetic meetings only."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import BreakGlassGrant
from smriti_backend.agent import builtin_tools
from smriti_backend.audit.models import AuditLog, AuditOutcome
from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.qa.service import run_question
from smriti_backend.settings import Settings, get_settings
from smriti_backend.telemetry import TelemetryWriter, get_telemetry

from .conftest import Actor, MakeActor, fake_embeddings
from .test_qa import PromptAwareClient, answer_launch, make_agent, plan_dmt, support_all
from .test_search import meeting
from .test_summaries_api import add_summary

pytestmark = pytest.mark.integration

REASON = "Owner reported a wrong action item; checking the transcript"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session]) -> None:
    monkeypatch.setattr(builtin_tools, "_embeddings", lambda: fake_embeddings(sessions))


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    writer = TelemetryWriter(sessions, flush_seconds=3600)
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    alice, root, other_admin = (
        make_actor("alice"),
        make_actor("root", Role.ADMIN),
        make_actor("ops", Role.ADMIN),
    )
    cid = meeting(
        sessions,
        alice,
        "Launch plan",
        28,
        [("Speaker 1", "The DMT launch moves to March"), ("Speaker 2", "Office shifting in June")],
    )
    with sessions() as db:
        segments = db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.conversation_id == cid)
            .order_by(TranscriptSegment.start_ms)
        ).all()
        transcript_id, segment_ids = segments[0].transcript_id, [s.id for s in segments]
    add_summary(sessions, str(cid), transcript_id, segment_ids)
    return {"alice": alice, "root": root, "ops": other_admin, "cid": cid}


def reads(client: TestClient, actor: Actor, cid: uuid.UUID) -> dict[str, int]:
    """Status codes for the meeting, its transcript and its summary."""
    return {
        what: client.get(f"/conversations/{cid}{path}", headers=actor.headers).status_code
        for what, path in (("meeting", ""), ("transcript", "/segments"), ("summary", "/summary"))
    }


def search_meetings(client: TestClient, actor: Actor) -> set[str]:
    body = client.get("/search", params={"q": "DMT launch"}, headers=actor.headers).json()
    return {h["conversation_id"] for h in body["results"]}


def request_grant(client: TestClient, actor: Actor, cid: object, reason: str = REASON) -> object:
    return client.post(
        "/admin/break-glass",
        json={"conversation_id": str(cid), "reason": reason},
        headers=actor.headers,
    )


def expire(sessions: sessionmaker[Session], grant_id: str) -> None:
    with sessions.begin() as db:
        db.execute(
            update(BreakGlassGrant)
            .where(BreakGlassGrant.id == uuid.UUID(grant_id))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )


def ask_and_answer(
    client: TestClient, sessions: sessionmaker[Session], actor: Actor, cid: uuid.UUID | None
) -> object:
    body: dict[str, object] = {"question": "When is the DMT launch?"}
    if cid is not None:
        body["conversation_id"] = str(cid)
    response = client.post("/questions", json=body, headers=actor.headers)
    if response.status_code != 202:
        return response
    qid = response.json()["id"]
    llm = PromptAwareClient(plan_dmt, answer_launch, support_all)
    run_question(uuid.UUID(qid), sessions, make_agent(sessions, llm))
    return client.get(f"/questions/{qid}", headers=actor.headers)


def test_admins_cannot_read_content_without_a_grant(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    root, cid = world["root"], world["cid"]
    assert reads(client, root, cid) == {"meeting": 404, "transcript": 404, "summary": 404}
    assert search_meetings(client, root) == set()
    assert str(cid) not in {
        c["id"] for c in client.get("/conversations", headers=root.headers).json()
    }
    # Q&A: asking about the meeting is 404, and a general question finds nothing in it.
    assert ask_and_answer(client, sessions, root, cid).status_code == 404  # type: ignore[attr-defined]
    answer = ask_and_answer(client, sessions, root, None).json()  # type: ignore[attr-defined]
    assert answer["status"] == "unknown" and answer["claims"] == []
    # The owner still sees everything (the data is there).
    assert reads(client, world["alice"], cid) == {"meeting": 200, "transcript": 200, "summary": 200}
    with sessions() as db:
        denied = db.scalars(
            select(AuditLog.resource_id).where(
                AuditLog.actor_user_id == root.id, AuditLog.outcome == AuditOutcome.DENIED
            )
        ).all()
    assert denied.count(str(cid)) >= 3  # meeting, transcript, summary


def test_a_grant_gives_read_only_access_until_it_expires(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    root, cid = world["root"], world["cid"]
    granted = request_grant(client, root, cid)
    assert granted.status_code == 201, granted.text  # type: ignore[attr-defined]
    grant = granted.json()  # type: ignore[attr-defined]
    assert grant["active"] and grant["reason"] == REASON
    lasts = datetime.fromisoformat(grant["expires_at"]) - datetime.fromisoformat(
        grant["created_at"]
    )
    assert timedelta(minutes=119) < lasts <= timedelta(minutes=121)  # default: 2 hours

    assert reads(client, root, cid) == {"meeting": 200, "transcript": 200, "summary": 200}
    assert client.get(f"/conversations/{cid}", headers=root.headers).json()["my_access"] == "viewer"
    assert search_meetings(client, root) == {str(cid)}
    answer = ask_and_answer(client, sessions, root, cid).json()  # type: ignore[attr-defined]
    assert answer["status"] == "answered"
    assert answer["claims"][0]["citations"][0]["conversation_id"] == str(cid)
    # Read-only: no edits, no sharing, no uploads.
    rename = client.put(
        f"/conversations/{cid}/speakers/Speaker 1",
        json={"display_name": "Priya"},
        headers=root.headers,
    )
    assert rename.status_code == 403
    shared = client.post(
        f"/conversations/{cid}/shares",
        json={"user_id": str(world["ops"].id), "level": "viewer"},
        headers=root.headers,
    )
    assert shared.status_code == 403
    # Another admin gets nothing from root's grant.
    assert reads(client, world["ops"], cid)["meeting"] == 404

    expire(sessions, grant["id"])
    assert reads(client, root, cid) == {"meeting": 404, "transcript": 404, "summary": 404}
    assert search_meetings(client, root) == set()
    again = client.get(f"/questions/{answer['id']}", headers=root.headers).json()
    assert again["withheld"] is True and again["claims"] == []
    listed = client.get("/admin/break-glass", headers=root.headers).json()
    assert [(g["id"], g["active"]) for g in listed] == [(grant["id"], False)]
    # Expired: a new grant may be requested (with a new reason).
    assert request_grant(client, root, cid).status_code == 201  # type: ignore[attr-defined]


def test_grants_and_every_read_are_audited(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    root, cid = world["root"], world["cid"]
    grant = request_grant(client, root, cid).json()  # type: ignore[attr-defined]
    reads(client, root, cid)
    search_meetings(client, root)
    client.get("/conversations", headers=root.headers)
    ask_and_answer(client, sessions, root, cid)

    with sessions() as db:
        created = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "break_glass_grant")
        ).one()
        assert created.actor_user_id == root.id and created.action.value == "create"
        assert created.details["reason"] == REASON
        assert created.details["conversation_id"] == str(cid)
        logged = db.scalars(
            select(AuditLog)
            .where(AuditLog.resource_type == "break_glass_read")
            .order_by(AuditLog.id)
        ).all()
    assert {e.actor_user_id for e in logged} == {root.id}
    assert {e.resource_id for e in logged} == {str(cid)}
    assert {e.details["grant_id"] for e in logged} == {grant["id"]}
    vias = [e.details["via"] for e in logged]
    assert vias.count("conversation") >= 3  # meeting, transcript, summary
    for via in ("search", "conversation list", "question", "agent tool search", "question answer"):
        assert via in vias, via
    # The owner's own reads are never break-glass reads.
    reads(client, world["alice"], cid)
    with sessions() as db:
        assert not db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "break_glass_read",
                AuditLog.actor_user_id == world["alice"].id,
            )
        ).all()


def test_revoking_or_demoting_ends_access_at_once(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    root, ops, cid = world["root"], world["ops"], world["cid"]
    grant = request_grant(client, root, cid).json()  # type: ignore[attr-defined]
    revoked = client.post(f"/admin/break-glass/{grant['id']}/revoke", headers=ops.headers)
    assert revoked.status_code == 200 and revoked.json()["active"] is False
    assert reads(client, root, cid)["meeting"] == 404

    request_grant(client, root, cid)
    assert reads(client, root, cid)["meeting"] == 200
    demoted = client.patch(f"/admin/users/{root.id}", json={"role": "member"}, headers=ops.headers)
    assert demoted.status_code == 200
    assert reads(client, root, cid)["meeting"] == 404
    with sessions() as db:
        edits = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "break_glass_grant", AuditLog.action == "edit"
            )
        ).all()
    assert [e.actor_user_id for e in edits] == [ops.id]


def test_requests_need_an_admin_a_reason_and_a_real_meeting(
    client: TestClient, world: dict
) -> None:
    root, cid = world["root"], world["cid"]
    assert request_grant(client, world["alice"], cid).status_code == 403  # type: ignore[attr-defined]
    assert request_grant(client, root, cid, "curious").status_code == 422  # type: ignore[attr-defined]
    assert request_grant(client, root, uuid.uuid4()).status_code == 404  # type: ignore[attr-defined]
    assert request_grant(client, root, cid).status_code == 201  # type: ignore[attr-defined]
    assert request_grant(client, root, cid).status_code == 409  # type: ignore[attr-defined]
    assert client.get("/admin/break-glass", headers=world["alice"].headers).status_code == 403


def test_the_duration_is_configurable(client: TestClient, world: dict) -> None:
    client.app.dependency_overrides[get_settings] = lambda: Settings(break_glass_minutes=15)  # type: ignore[attr-defined]
    grant = request_grant(client, world["root"], world["cid"]).json()  # type: ignore[attr-defined]
    lasts = datetime.fromisoformat(grant["expires_at"]) - datetime.fromisoformat(
        grant["created_at"]
    )
    assert timedelta(minutes=14) < lasts <= timedelta(minutes=16)


# --- owner notification and maker-checker (13.1) ------------------------------------


def owner_notices(client: TestClient, owner: Actor) -> list[dict]:
    body = client.get("/notifications", headers=owner.headers).json()
    return [n for n in body if n["kind"] == "break_glass_started"]


def test_the_owner_is_notified_when_a_grant_starts(client: TestClient, world: dict) -> None:
    alice, root, cid = world["alice"], world["root"], world["cid"]
    assert owner_notices(client, alice) == []
    grant = request_grant(client, root, cid).json()  # type: ignore[attr-defined]

    [notice] = owner_notices(client, alice)
    assert notice["conversation_id"] == str(cid) and notice["read_at"] is None
    assert notice["payload"]["grant_id"] == grant["id"]
    assert notice["payload"]["admin_username"] == "root"
    assert notice["payload"]["reason"] == REASON and notice["payload"]["approved_by"] is None
    # Only the owner sees it; they can mark it read.
    assert owner_notices(client, root) == []
    assert (
        client.post(f"/notifications/{notice['id']}/read", headers=root.headers).status_code == 404
    )
    read = client.post(f"/notifications/{notice['id']}/read", headers=alice.headers)
    assert read.status_code == 200 and read.json()["read_at"] is not None


@pytest.fixture
def approval_on(client: TestClient) -> None:
    client.app.dependency_overrides[get_settings] = lambda: Settings(  # type: ignore[attr-defined]
        break_glass_requires_approval=True
    )


def decide(client: TestClient, actor: Actor, request_id: str, decision: str = "approve") -> object:
    return client.post(
        f"/admin/approval-requests/{request_id}/decision",
        json={"decision": decision, "comment": "checked the reason"},
        headers=actor.headers,
    )


def test_with_approval_on_a_second_admin_must_approve_and_never_the_requester(
    client: TestClient, world: dict, sessions: sessionmaker[Session], approval_on: None
) -> None:
    alice, root, ops, cid = world["alice"], world["root"], world["ops"], world["cid"]
    pending = request_grant(client, root, cid)
    assert pending.status_code == 202, pending.text  # type: ignore[attr-defined]
    req = pending.json()  # type: ignore[attr-defined]
    assert req["status"] == "pending_approval" and req["minutes"] == 120
    # Nothing starts before approval: no access, no notice.
    assert reads(client, root, cid)["meeting"] == 404
    assert owner_notices(client, alice) == []
    assert request_grant(client, root, cid).status_code == 409  # type: ignore[attr-defined]

    # The requester cannot approve (or reject) their own request.
    for decision in ("approve", "reject"):
        assert decide(client, root, req["request_id"], decision).status_code == 403  # type: ignore[attr-defined]
    # Members cannot decide at all.
    assert decide(client, alice, req["request_id"]).status_code == 403  # type: ignore[attr-defined]
    assert reads(client, root, cid)["meeting"] == 404

    approved = decide(client, ops, req["request_id"])
    assert approved.status_code == 200, approved.text  # type: ignore[attr-defined]
    body = approved.json()  # type: ignore[attr-defined]
    assert body["status"] == "approved" and body["decided_by"] == str(ops.id)
    assert reads(client, root, cid) == {"meeting": 200, "transcript": 200, "summary": 200}
    assert reads(client, ops, cid)["meeting"] == 404  # the checker gets no access
    assert decide(client, ops, req["request_id"]).status_code == 409  # type: ignore[attr-defined]
    [notice] = owner_notices(client, alice)
    assert notice["payload"]["approved_by"] == str(ops.id)
    assert notice["payload"]["grant_id"] == body["result"]["grant_id"]

    with sessions() as db:
        entries = db.scalars(
            select(AuditLog)
            .where(AuditLog.resource_type.in_(["approval_request", "break_glass_grant"]))
            .order_by(AuditLog.id)
        ).all()
        summary = [
            (e.resource_type, e.action.value, e.outcome.value, e.actor_user_id) for e in entries
        ]
    assert ("approval_request", "create", "success", root.id) in summary
    assert summary.count(("approval_request", "edit", "denied", root.id)) == 2
    assert ("approval_request", "edit", "success", ops.id) in summary
    grant_entry = next(e for e in entries if e.resource_type == "break_glass_grant")
    assert grant_entry.details["approved_by"] == str(ops.id)
    assert grant_entry.details["reason"] == REASON


def test_a_rejected_request_never_grants_access(
    client: TestClient, world: dict, approval_on: None
) -> None:
    root, ops, cid = world["root"], world["ops"], world["cid"]
    req = request_grant(client, root, cid).json()  # type: ignore[attr-defined]
    rejected = decide(client, ops, req["request_id"], "reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"  # type: ignore[attr-defined]
    assert reads(client, root, cid)["meeting"] == 404
    assert owner_notices(client, world["alice"]) == []
    listed = client.get("/admin/approval-requests", headers=ops.headers).json()
    assert [(r["id"], r["status"]) for r in listed] == [(req["request_id"], "rejected")]


def test_the_database_refuses_a_maker_who_checks(
    client: TestClient, world: dict, sessions: sessionmaker[Session], approval_on: None
) -> None:
    from sqlalchemy.exc import IntegrityError

    from smriti_backend.governance.models import ApprovalRequest

    req = request_grant(client, world["root"], world["cid"]).json()  # type: ignore[attr-defined]
    with pytest.raises(IntegrityError, match="maker_is_not_checker"), sessions.begin() as db:
        db.execute(
            update(ApprovalRequest)
            .where(ApprovalRequest.id == uuid.UUID(req["request_id"]))
            .values(decided_by=world["root"].id, status="approved")
        )
