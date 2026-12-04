"""Plan 14.8: My Smriti, the personal home page. Each section holds only what the
user may see (SQL), a user never sees another user's items, empty states are
empty, counts match the sections, preferences are saved and audited. Synthetic
data only."""

import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.actions import service as action_service
from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
    AssigneeStatus,
    DeadlineSource,
)
from smriti_backend.audit.models import AuditLog
from smriti_backend.conversations.deletion import KIND as DELETION_KIND
from smriti_backend.conversations.models import SpeakerName
from smriti_backend.governance.models import ApprovalRequest, RequestStatus
from smriti_backend.home import service as home_service
from smriti_backend.home.preferences import summary_language_for
from smriti_backend.notifications.models import Notification

from .conftest import Actor, MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration

TODAY = date(2026, 12, 2)  # a Wednesday; the week ends Sunday 6 December


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(home_service, "local_today", lambda: TODAY)
    monkeypatch.setattr(action_service, "local_today", lambda: TODAY)


def point(
    db: Session,
    cid: uuid.UUID,
    title: str,
    assignee: Actor | None = None,
    *,
    label: str | None = None,
    due: date | None = None,
    source: DeadlineSource = DeadlineSource.STATED,
    acceptance: Acceptance = Acceptance.BINDING,
    status: AssigneeStatus = AssigneeStatus.PENDING,
) -> uuid.UUID:
    p = ActionPoint(title=title, origin_conversation_id=cid, evidence_segment_ids=["s1"])
    db.add(p)
    db.flush()
    db.add(
        ActionPointAssignee(
            action_point_id=p.id,
            user_id=assignee.id if assignee else None,
            display_name=assignee.username if assignee else f"unconfirmed ({label})",
            speaker_label=label,
            confirmed=assignee is not None,
            status=status,
        )
    )
    if due is not None:
        db.add(
            ActionPointDeadline(
                action_point_id=p.id,
                due_date=due,
                stated_as="by then" if source == DeadlineSource.STATED else None,
                evidence_segment_ids=["s1"] if source == DeadlineSource.STATED else [],
                source=source,
                reason="Set by Smriti: none was said"
                if source == DeadlineSource.SMRITI_SET
                else None,
                acceptance=acceptance,
            )
        )
    return p.id


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, bob, carol = make_actor("alice"), make_actor("bob"), make_actor("carol")
    mine = meeting(sessions, alice, "Alice sync", 20, [("Speaker 1", "hello")])
    secret = meeting(sessions, bob, "Bob secret", 21, [("Speaker 1", "hidden")])
    # Alice spoke here (her name was confirmed), but it was never shared with her.
    unshared = meeting(sessions, bob, "Bob unshared", 22, [("Speaker 2", "hi")])
    # Alice spoke here and it is shared with her: "attended".
    shared = meeting(sessions, bob, "Bob shared", 23, [("Speaker 2", "hi")])
    with sessions.begin() as db:
        for cid in (unshared, shared):
            db.add(
                SpeakerName(conversation_id=cid, speaker_label="Speaker 2", display_name="Alice")
            )
        db.add(
            ConversationAccess(conversation_id=shared, user_id=alice.id, level=AccessLevel.VIEWER)
        )
        ids = {
            "today": point(db, mine, "Send the deck", alice, due=TODAY),
            "week": point(
                db, mine, "Call the vendor", alice, due=TODAY + timedelta(days=3),
                source=DeadlineSource.MANUAL, acceptance=Acceptance.ACCEPTED,
            ),
            "late": point(db, mine, "File the report", alice, due=TODAY - timedelta(days=3)),
            "accept": point(
                db, mine, "Book the room", alice, due=TODAY + timedelta(days=7),
                source=DeadlineSource.SMRITI_SET, acceptance=Acceptance.PENDING,
            ),
            "done": point(db, mine, "Old task", alice, status=AssigneeStatus.DONE),
            "unnamed": point(db, mine, "Fix the printer", label="Speaker 3"),
            "bob_secret": point(db, secret, "Bob hidden task", bob),
            "bob_unnamed": point(db, secret, "Bob unnamed task", label="Speaker 4"),
            "bob_shared": point(db, shared, "Bob waits on alice", bob),
            "bob_blocked_hidden": point(db, secret, "Bob hidden waits", bob),
        }  # fmt: skip
        # Alice's "Call the vendor" waits on bob's hidden task: no title may leak.
        db.add(ActionPointDependency(action_point_id=ids["week"], blocked_by_id=ids["bob_secret"]))
        # Bob's shared action point waits on alice: shown to her.
        db.add(ActionPointDependency(action_point_id=ids["bob_shared"], blocked_by_id=ids["today"]))
        # Bob's hidden one waits on alice too: she cannot open it, so it stays out.
        db.add(
            ActionPointDependency(
                action_point_id=ids["bob_blocked_hidden"], blocked_by_id=ids["today"]
            )
        )
        db.add(
            Notification(
                user_id=alice.id,
                kind="break_glass_started",
                conversation_id=mine,
                payload={"kind": "break_glass_started", "admin_username": "root", "reason": "x"},
            )
        )
        db.add(
            Notification(
                user_id=bob.id,
                kind="break_glass_started",
                conversation_id=secret,
                payload={"kind": "break_glass_started"},
            )
        )
        db.add(
            ApprovalRequest(
                kind=DELETION_KIND,
                payload={"conversation_id": str(mine)},
                requested_by=alice.id,
                status=RequestStatus.PENDING,
            )
        )
    return {
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "mine": mine,
        "secret": secret,
        "unshared": unshared,
        "shared": shared,
        **ids,
    }


def home(client: TestClient, actor: Actor) -> dict:
    response = client.get("/me/home", headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


def titles(items: list[dict]) -> list[str]:
    return [i["title"] for i in items]


def test_my_day_lists_due_overdue_and_deadlines_to_accept(client: TestClient, world: dict) -> None:
    day = home(client, world["alice"])["my_day"]
    assert (day["today"], day["week_ends"]) == ("2026-12-02", "2026-12-06")
    assert titles(day["due_today"]) == ["Send the deck"]
    assert titles(day["due_this_week"]) == ["Call the vendor"]
    assert titles(day["overdue"]) == ["File the report"]
    # Set by Smriti and not accepted yet: asks for acceptance, never "due" (rule 3).
    assert titles(day["awaiting_acceptance"]) == ["Book the room"]


def test_blockers_show_who_and_since_when_without_leaking_hidden_work(
    client: TestClient, world: dict
) -> None:
    blockers = home(client, world["alice"])["blockers"]
    [blocking] = blockers["blocking_me"]
    assert blocking["point"]["title"] == "Call the vendor" and blocking["since"]
    # Bob's task is in a meeting alice cannot open: no title, no names.
    assert blocking["waiting_on"] == {"visible": False, "point": None, "assignees": []}
    [waiting] = blockers["waiting_on_me"]
    assert waiting["point"]["title"] == "Bob waits on alice"
    assert waiting["waiting_on"]["point"]["title"] == "Send the deck"
    # The action points API counts the hidden blocker but never names it.
    vendor = client.get(f"/action-points/{world['week']}", headers=world["alice"].headers).json()
    assert (vendor["blocked_by"], vendor["hidden_blocked_by"]) == ([], 1)
    # Bob's own view: alice's meeting is not his, so her side of the link stays hidden.
    bob = home(client, world["bob"])["blockers"]
    assert bob["waiting_on_me"] == []


def test_to_confirm_speakers_notices_and_counts(client: TestClient, world: dict) -> None:
    body = home(client, world["alice"])
    confirm = body["to_confirm"]
    assert [(s["conversation_title"], s["speaker_labels"]) for s in confirm["speakers"]] == [
        ("Alice sync", ["Speaker 3"])
    ]
    assert sorted(n["kind"] for n in confirm["notices"]) == [
        "break_glass_started",
        "deletion_pending",
    ]
    assert confirm["proposals"] == [] and confirm["approvals"] == []
    # Inbox: no approvals or proposals, one unread notification (14.12).
    assert body["counts"] == {"overdue": 1, "to_confirm": 3, "awaiting_acceptance": 1, "inbox": 1}
    counts = client.get("/me/counts", headers=world["alice"].headers)
    assert counts.status_code == 200 and counts.json() == body["counts"]


def test_the_inbox_count_follows_unread_notifications(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    def inbox() -> int:
        return client.get("/me/counts", headers=world["alice"].headers).json()["inbox"]

    assert inbox() == 1
    with sessions.begin() as db:
        db.add(Notification(user_id=world["alice"].id, kind="assignment_changed", payload={}))
    assert inbox() == 2
    for n in client.get("/notifications", headers=world["alice"].headers).json():
        client.post(f"/notifications/{n['id']}/read", headers=world["alice"].headers)
    assert inbox() == 0
    # Someone else's notifications never count.
    assert client.get("/me/counts", headers=world["bob"].headers).json()["inbox"] == 1


def test_meetings_i_own_or_attended_and_can_open(client: TestClient, world: dict) -> None:
    meetings = home(client, world["alice"])["meetings"]
    assert [(m["title"], m["role"]) for m in meetings] == [
        ("Bob shared", "attended"),
        ("Alice sync", "owner"),
    ]
    sync = meetings[1]
    assert sync["summary_status"] == "not_yet"
    assert sorted(titles(sync["my_action_points"])) == [
        "Book the room",
        "Call the vendor",
        "File the report",
        "Old task",
        "Send the deck",
    ]


def test_commitments_hold_everything_assigned_to_me_with_history(
    client: TestClient, world: dict
) -> None:
    commitments = home(client, world["alice"])["commitments"]
    # Open first, soonest deadline first; done last.
    assert titles(commitments) == [
        "File the report",
        "Send the deck",
        "Call the vendor",
        "Book the room",
        "Old task",
    ]
    assert commitments[-1]["status"] == "done"
    assert all(c["deadline_history"] is not None for c in commitments)


def test_a_user_never_sees_another_users_items(client: TestClient, world: dict) -> None:
    alice_text = client.get("/me/home", headers=world["alice"].headers).text
    for hidden in ("bob_secret", "bob_unnamed", "bob_blocked_hidden", "secret", "unshared"):
        assert str(world[hidden]) not in alice_text, hidden
    for text in ("Bob hidden", "Bob unnamed", "Bob secret", "Bob unshared", "Speaker 4"):
        assert text not in alice_text, text
    bob = home(client, world["bob"])
    bob_text = client.get("/me/home", headers=world["bob"].headers).text
    for mine in ("today", "week", "late", "accept", "done", "unnamed", "mine"):
        assert str(world[mine]) not in bob_text, mine
    assert "Alice sync" not in bob_text and "Speaker 3" not in bob_text
    assert [s["speaker_labels"] for s in bob["to_confirm"]["speakers"]] == [["Speaker 4"]]
    assert [n["conversation_title"] for n in bob["to_confirm"]["notices"]] == ["Bob secret"]


def test_a_new_user_gets_empty_sections(client: TestClient, world: dict) -> None:
    body = home(client, world["carol"])
    assert body["counts"] == {"overdue": 0, "to_confirm": 0, "awaiting_acceptance": 0, "inbox": 0}
    assert body["meetings"] == [] and body["commitments"] == []
    assert all(v == [] for k, v in body["my_day"].items() if k not in ("today", "week_ends"))
    assert body["blockers"] == {"blocking_me": [], "waiting_on_me": []}
    assert body["to_confirm"] == {"speakers": [], "proposals": [], "approvals": [], "notices": []}


def test_reads_are_audited_and_need_a_login(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    assert client.get("/me/home").status_code == 401
    assert client.get("/me/counts").status_code == 401
    home(client, world["alice"])
    with sessions() as db:
        entry = db.scalars(select(AuditLog).where(AuditLog.resource_type == "my_smriti")).one()
        assert entry.actor_user_id == world["alice"].id
        assert entry.details == {"commitments": 5, "meetings": 2, "overdue": 1, "to_confirm": 3}


def test_preferences_default_save_partially_and_are_audited(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice = world["alice"]
    first = client.get("/me/preferences", headers=alice.headers).json()
    assert first["summary_language"] is None and first["notification_channel"] == "in_app"
    assert first["home_page"] == "my_smriti" and first["action_board_view"] == "mine"
    assert first["delivery_available"] == ["in_app"] and first["digest_available"] is False
    saved = client.put(
        "/me/preferences",
        json={"summary_language": "Hindi", "digest_time": "08:30:00", "home_page": "conversations"},
        headers=alice.headers,
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert (body["summary_language"], body["digest_time"], body["home_page"]) == (
        "Hindi",
        "08:30:00",
        "conversations",
    )
    assert body["action_board_view"] == "mine"  # not sent: unchanged
    cleared = client.put("/me/preferences", json={"digest_time": None}, headers=alice.headers)
    assert cleared.json()["digest_time"] is None
    bad = client.put("/me/preferences", json={"home_page": None}, headers=alice.headers)
    assert bad.status_code == 422
    assert (
        client.put(
            "/me/preferences", json={"notification_channel": "pigeon"}, headers=alice.headers
        ).status_code
        == 422
    )
    # Only alice's own row changed.
    assert client.get("/me/preferences", headers=world["bob"].headers).json()["home_page"] == (
        "my_smriti"
    )
    with sessions() as db:
        edits = [
            a.details
            for a in db.scalars(
                select(AuditLog)
                .where(AuditLog.resource_type == "user_preferences", AuditLog.action == "edit")
                .order_by(AuditLog.id)
            )
        ]
        assert edits[0] == {
            "summary_language": {"from": None, "to": "Hindi"},
            "digest_time": {"from": None, "to": "08:30:00"},
            "home_page": {"from": "my_smriti", "to": "conversations"},
        }
        assert edits[1] == {"digest_time": {"from": "08:30:00", "to": None}}
        # New summaries of alice's meetings use her language; bob's keep the default.
        assert summary_language_for(db, world["mine"], "English") == "Hindi"
        assert summary_language_for(db, world["secret"], "English") == "English"
