"""Plan 10.8: when a blocking action point becomes done or overdue, the assignees
of the dependent ones are notified (through the channel guard), once per event.
Synthetic data only."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
    DeadlineSource,
)
from smriti_backend.actions.overdue import mark_overdue
from smriti_backend.actions.status import local_today
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.notifications.models import Notification

from .conftest import Actor, MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, priya, anil = make_actor("alice"), make_actor("priya"), make_actor("anil")
    cid = meeting(sessions, alice, "Planning", 20, [("Speaker 1", "Venue after the budget")])
    with sessions.begin() as db:
        seg = str(db.scalars(select(TranscriptSegment.id)).one())

        def point(title: str) -> ActionPoint:
            p = ActionPoint(title=title, origin_conversation_id=cid, evidence_segment_ids=[seg])
            db.add(p)
            db.flush()
            return p

        budget = point("Approve the budget, call 9876543210")
        venue = point("Book the venue")
        late = point("Sign the contract")
        catering = point("Order catering")
        db.add(
            ActionPointAssignee(
                action_point_id=budget.id,
                user_id=priya.id,
                display_name="Priya",
                confirmed=True,
                evidence_segment_ids=[seg],
            )
        )
        for p in (venue, catering):
            db.add(
                ActionPointAssignee(
                    action_point_id=p.id,
                    user_id=anil.id,
                    display_name="Anil",
                    confirmed=True,
                    evidence_segment_ids=[seg],
                )
            )
            db.add(
                ActionPointAssignee(
                    action_point_id=p.id,
                    display_name="unconfirmed (Speaker 2)",
                    speaker_label="Speaker 2",
                    evidence_segment_ids=[seg],
                )
            )
        db.add(
            ActionPointDependency(
                action_point_id=venue.id, blocked_by_id=budget.id, evidence_segment_ids=[seg]
            )
        )
        db.add(
            ActionPointDependency(
                action_point_id=catering.id, blocked_by_id=late.id, evidence_segment_ids=[seg]
            )
        )
        db.add(
            ActionPointDeadline(
                action_point_id=late.id,
                active=True,
                source=DeadlineSource.STATED,
                stated_as="yesterday",
                due_date=local_today() - timedelta(days=1),
                evidence_segment_ids=[seg],
                acceptance=Acceptance.BINDING,
            )
        )
        assignee = db.scalars(
            select(ActionPointAssignee).where(ActionPointAssignee.action_point_id == budget.id)
        ).one()
        ids = {
            "budget": budget.id,
            "venue": venue.id,
            "late": late.id,
            "catering": catering.id,
            "budget_assignee": assignee.id,
        }
    return {"alice": alice, "priya": priya, "anil": anil, **ids}


def alerts(sessions: sessionmaker[Session], actor: Actor) -> list[dict]:
    with sessions() as db:
        return [
            n.payload
            for n in db.scalars(
                select(Notification)
                .where(Notification.user_id == actor.id, Notification.kind == "dependency_update")
                .order_by(Notification.created_at)
            )
        ]


def test_a_blocker_done_notifies_the_dependents_assignees_once(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    url = f"/action-points/{world['budget']}/assignees/{world['budget_assignee']}"
    assert (
        client.patch(url, json={"status": "done"}, headers=world["priya"].headers).json()["status"]
        == "done"
    )
    [alert] = alerts(sessions, world["anil"])
    assert (alert["event"], alert["dependent_title"]) == ("done", "Book the venue")
    assert alert["blocker_id"] == str(world["budget"])
    # Through the channel guard: no PII leaves in the alert.
    assert alert["blocker_title"] == "Approve the budget, call [PHONE]"
    assert alerts(sessions, world["priya"]) == []  # the blocker's own assignee: not a dependent
    # Done again after a reopen: no duplicate alert for the same event.
    client.patch(url, json={"status": "in_progress"}, headers=world["priya"].headers)
    client.patch(url, json={"status": "done"}, headers=world["priya"].headers)
    assert len(alerts(sessions, world["anil"])) == 1


def test_a_blocker_becoming_overdue_notifies_too(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as db:
        mark_overdue(db)
    [alert] = alerts(sessions, world["anil"])
    assert (alert["event"], alert["blocker_title"], alert["dependent_title"]) == (
        "overdue",
        "Sign the contract",
        "Order catering",
    )
    with sessions.begin() as db:
        mark_overdue(db)  # already overdue: nothing new
    assert len(alerts(sessions, world["anil"])) == 1


def test_an_explicit_close_as_done_notifies(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    closed = client.post(
        f"/action-points/{world['budget']}/close",
        json={"status": "done", "reason": "approved"},
        headers=world["alice"].headers,
    )
    assert closed.status_code == 200
    assert [a["event"] for a in alerts(sessions, world["anil"])] == ["done"]
    with sessions() as db:  # the unconfirmed assignee (no user) gets nothing; nothing else was sent
        assert (
            len(
                db.scalars(
                    select(Notification).where(Notification.kind == "dependency_update")
                ).all()
            )
            == 1
        )
    assert datetime.now(UTC)  # (timestamps come from the database)
