"""Plan 10.2: action points across meetings. Per-assignee status, the database's
refusals, only binding deadlines make anything overdue, and who sees and changes
what. Synthetic data only."""

import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
    ActionStatus,
    AssigneeStatus,
    DeadlineSource,
    ProposalState,
    StatusProposal,
)
from smriti_backend.actions.status import derive_status, local_today
from smriti_backend.audit.models import AuditLog
from smriti_backend.conversations.models import TranscriptSegment

from .conftest import Actor, MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, viewer, editor = make_actor("alice"), make_actor("victor"), make_actor("edith")
    priya, stranger = make_actor("priya"), make_actor("sam")
    cid = meeting(sessions, alice, "Launch", 20, [("Speaker 1", "Priya will send the deck")])
    with sessions.begin() as db:
        for user, level in ((viewer, AccessLevel.VIEWER), (editor, AccessLevel.EDITOR)):
            db.add(ConversationAccess(conversation_id=cid, user_id=user.id, level=level))
        seg = str(db.scalars(select(TranscriptSegment.id)).first())
        point = ActionPoint(
            title="Send the deck", origin_conversation_id=cid, evidence_segment_ids=[seg]
        )
        db.add(point)
        db.flush()
        mine = ActionPointAssignee(
            action_point_id=point.id, user_id=priya.id, display_name="Priya", confirmed=True,
            evidence_segment_ids=[seg],
        )  # fmt: skip
        other = ActionPointAssignee(
            action_point_id=point.id,
            display_name="Rahul",
            confirmed=True,
            evidence_segment_ids=[seg],
        )
        db.add_all([mine, other])
        db.flush()
        ids = {"point": point.id, "priya_a": mine.id, "rahul_a": other.id}
    return {"alice": alice, "viewer": viewer, "editor": editor, "priya": priya,
            "stranger": stranger, "cid": cid, "seg": seg, **ids}  # fmt: skip


def url(world: dict, suffix: str = "") -> str:
    return f"/action-points/{world['point']}{suffix}"


def set_status(client: TestClient, world: dict, actor: Actor, who: str, status: str) -> object:
    return client.patch(
        url(world, f"/assignees/{world[who]}"), json={"status": status}, headers=actor.headers
    )


# --- the database refuses what rule 3 forbids ---------------------------------------


def test_the_database_refuses_deadlines_without_evidence_or_reason(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    def add(**fields: object) -> None:
        with sessions.begin() as db:
            db.add(ActionPointDeadline(action_point_id=world["point"], **fields))

    with pytest.raises(IntegrityError, match="stated_deadline_needs_evidence"):
        add(source=DeadlineSource.STATED, due_date=date(2026, 11, 27), stated_as="by Friday",
            evidence_segment_ids=[], acceptance=Acceptance.BINDING)  # fmt: skip
    for reason in (None, "   "):
        with pytest.raises(IntegrityError, match="smriti_deadline_needs_reason"):
            add(source=DeadlineSource.SMRITI_SET, due_date=date(2026, 11, 29), reason=reason,
                evidence_segment_ids=[], acceptance=Acceptance.PENDING)  # fmt: skip
    add(source=DeadlineSource.STATED, due_date=date(2026, 11, 27), stated_as="by Friday",
        evidence_segment_ids=[world["seg"]], acceptance=Acceptance.BINDING)  # fmt: skip
    with pytest.raises(IntegrityError, match="uq_action_point_active_deadline"):
        add(source=DeadlineSource.MANUAL, due_date=date(2026, 11, 30), evidence_segment_ids=[],
            acceptance=Acceptance.ACCEPTED)  # fmt: skip


def test_the_database_refuses_self_links_and_uncited_ai_action_points(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    with pytest.raises(IntegrityError, match="no_self_dependency"), sessions.begin() as db:
        db.add(ActionPointDependency(action_point_id=world["point"], blocked_by_id=world["point"]))
    with (
        pytest.raises(IntegrityError, match="action_point_needs_evidence"),
        sessions.begin() as db,
    ):
        db.add(ActionPoint(title="x", origin_conversation_id=world["cid"], evidence_segment_ids=[]))
    with sessions.begin() as db:  # a person may create one without evidence
        db.add(
            ActionPoint(
                title="x", origin_conversation_id=world["cid"], evidence_segment_ids=[],
                created_by=world["alice"].id,
            )
        )  # fmt: skip


# --- status: one per assignee; done only when all are done --------------------------


def test_each_assignee_has_a_status_and_done_needs_all(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    priya, editor = world["priya"], world["editor"]
    assert client.get(url(world), headers=priya.headers).json()["status"] == "open"
    body = set_status(client, world, priya, "priya_a", "done").json()  # type: ignore[attr-defined]
    assert body["status"] == "in_progress"
    assert {a["display_name"]: a["status"] for a in body["assignees"]} == {
        "Priya": "done", "Rahul": "pending",
    }  # fmt: skip
    assert set_status(client, world, editor, "rahul_a", "blocked").json()["status"] == "blocked"  # type: ignore[attr-defined]
    assert set_status(client, world, editor, "rahul_a", "done").json()["status"] == "done"  # type: ignore[attr-defined]
    with sessions() as db:
        assert db.get(ActionPoint, world["point"]).status == ActionStatus.DONE  # type: ignore[union-attr]


def test_an_explicit_close_ends_it_whatever_the_assignees(client: TestClient, world: dict) -> None:
    closed = client.post(
        url(world, "/close"), json={"status": "dropped", "reason": "plan changed"},
        headers=world["alice"].headers,
    )  # fmt: skip
    body = closed.json()
    assert body["status"] == "dropped" and body["closed_by"] == str(world["alice"].id)
    assert [a["status"] for a in body["assignees"]] == ["pending", "pending"]


def test_only_binding_deadlines_make_an_action_point_overdue(world: dict) -> None:
    point = ActionPoint(title="x", origin_conversation_id=world["cid"], evidence_segment_ids=["s"])
    point.status, point.closed_at = ActionStatus.OPEN, None
    today = local_today()
    past = today - timedelta(days=1)

    def deadline(acceptance: Acceptance, due: date | None = past) -> ActionPointDeadline:
        return ActionPointDeadline(due_date=due, acceptance=acceptance, active=True)

    assert derive_status(point, [], deadline(Acceptance.PENDING), today) == ActionStatus.OPEN
    assert derive_status(point, [], deadline(Acceptance.CHANGED), today) == ActionStatus.OPEN
    assert derive_status(point, [], deadline(Acceptance.BINDING, None), today) == ActionStatus.OPEN
    assert derive_status(point, [], deadline(Acceptance.BINDING), today) == ActionStatus.OVERDUE
    assert derive_status(point, [], deadline(Acceptance.ACCEPTED), today) == ActionStatus.OVERDUE
    assert (
        derive_status(point, [], deadline(Acceptance.ACCEPTED, today), today) == ActionStatus.OPEN
    )
    done = ActionPointAssignee(status=AssigneeStatus.DONE)
    assert derive_status(point, [done], deadline(Acceptance.BINDING), today) == ActionStatus.DONE


# --- permissions ----------------------------------------------------------------------


def test_who_sees_and_who_changes_what(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    # Anyone who can see the meeting sees it; the assignee always sees their own.
    for who in ("alice", "viewer", "editor", "priya"):
        assert client.get(url(world), headers=world[who].headers).status_code == 200, who
    assert client.get(url(world), headers=world["stranger"].headers).status_code == 404
    assert client.get("/action-points", headers=world["stranger"].headers).json() == []
    mine = client.get("/action-points", params={"mine": True}, headers=world["priya"].headers)
    assert [p["id"] for p in mine.json()] == [str(world["point"])]
    # Priya can't open the meeting itself, only her action point.
    assert (
        client.get(f"/conversations/{world['cid']}", headers=world["priya"].headers).status_code
        == 404
    )
    # Status: your own, or anyone's as an editor; a viewer changes nothing.
    assert set_status(client, world, world["priya"], "rahul_a", "done").status_code == 403  # type: ignore[attr-defined]
    assert set_status(client, world, world["viewer"], "priya_a", "done").status_code == 403  # type: ignore[attr-defined]
    assert set_status(client, world, world["stranger"], "priya_a", "done").status_code == 404  # type: ignore[attr-defined]
    # Closing: editors of the origin meeting only.
    for who, code in (("viewer", 403), ("priya", 403), ("editor", 200)):
        response = client.post(
            url(world, "/close"), json={"status": "done", "reason": "shipped"},
            headers=world[who].headers,
        )  # fmt: skip
        assert response.status_code == code, who
    with sessions() as db:
        actions = [
            (a.action.value, (a.details or {}).get("closed"))
            for a in db.scalars(
                select(AuditLog)
                .where(AuditLog.resource_type == "action_point")
                .order_by(AuditLog.id)
            )
        ]
    assert ("edit", "done") in actions and actions.count(("read", None)) >= 4


def test_unknown_ids_are_404(client: TestClient, world: dict) -> None:
    assert (
        client.get(f"/action-points/{uuid.uuid4()}", headers=world["alice"].headers).status_code
        == 404
    )
    response = client.patch(
        url(world, f"/assignees/{uuid.uuid4()}"), json={"status": "done"},
        headers=world["alice"].headers,
    )  # fmt: skip
    assert response.status_code == 404


def test_editors_correct_the_title_with_telemetry(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    from smriti_backend.telemetry import TelemetryWriter, get_telemetry
    from smriti_backend.telemetry.models import TelemetryEvent

    writer = TelemetryWriter(sessions, flush_seconds=3600, batch_size=100, max_buffer=100)
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    try:
        listed = client.get(url(world), headers=world["editor"].headers).json()
        assert listed["can_edit"] is True
        assert client.get(url(world), headers=world["priya"].headers).json()["can_edit"] is False
        for who in ("viewer", "priya"):
            r = client.patch(url(world), json={"title": "x"}, headers=world[who].headers)
            assert r.status_code == 403
        r = client.patch(
            url(world), json={"title": " Send the final deck "}, headers=world["editor"].headers
        )
        assert r.status_code == 200 and r.json()["title"] == "Send the final deck"
        writer.flush()
        with sessions() as db:
            [event] = db.scalars(
                select(TelemetryEvent).where(TelemetryEvent.event_type == "action_point_edited")
            ).all()
            assert (event.before_text, event.after_text) == ("Send the deck", "Send the final deck")
            assert event.edit_distance == 6
            assert (
                db.scalars(
                    select(AuditLog).where(
                        AuditLog.resource_type == "action_point", AuditLog.action == "edit"
                    )
                ).first()
                is not None
            )
    finally:
        writer.stop()


def test_pending_proposals_list_only_what_i_may_decide(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    # Plan 14.6: the approvals screen lists proposals waiting for my decision.
    with sessions.begin() as db:
        about_priya = StatusProposal(
            action_point_id=world["point"],
            assignee_id=world["priya_a"],
            conversation_id=world["cid"],
            proposed_status=AssigneeStatus.DONE,
            quote="the deck is out",
            segment_ids=[world["seg"]],
        )
        about_rahul = StatusProposal(
            action_point_id=world["point"],
            assignee_id=world["rahul_a"],
            conversation_id=world["cid"],
            proposed_status=AssigneeStatus.BLOCKED,
            quote="waiting on legal",
            segment_ids=[world["seg"]],
        )
        decided = StatusProposal(
            action_point_id=world["point"],
            assignee_id=world["priya_a"],
            conversation_id=world["cid"],
            proposed_status=AssigneeStatus.IN_PROGRESS,
            quote="started",
            segment_ids=[world["seg"]],
            state=ProposalState.REJECTED,
        )
        db.add_all([about_priya, about_rahul, decided])
        db.flush()
        ids = {"priya": str(about_priya.id), "rahul": str(about_rahul.id)}

    def listed(who: str) -> list[dict]:
        r = client.get("/action-points/proposals", headers=world[who].headers)
        assert r.status_code == 200, r.text
        return r.json()

    mine = listed("priya")  # only the one about her
    assert [p["id"] for p in mine] == [ids["priya"]]
    assert mine[0]["action_point_title"] == "Send the deck"
    assert mine[0]["assignee_name"] == "Priya" and mine[0]["quote"] == "the deck is out"
    # Editors of the meeting decide any; viewers and strangers none.
    assert {p["id"] for p in listed("editor")} == set(ids.values())
    assert {p["id"] for p in listed("alice")} == set(ids.values())
    assert listed("viewer") == [] and listed("stranger") == []
