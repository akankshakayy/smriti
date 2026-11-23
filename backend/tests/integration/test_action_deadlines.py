"""Plan 10.5: with no deadline said, Smriti sets one (labelled, with a reason,
pending, from config); assignees accept or change it, audited; only binding or
accepted deadlines ever make an action point overdue. Synthetic data only."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions import deadlines as deadline_rules
from smriti_backend.actions.models import ActionPoint, ActionPointDeadline
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import User
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.settings import Settings
from smriti_worker.actions import run_extraction

from .conftest import Actor, MakeActor
from .test_action_extraction import ActionsLLM
from .test_search import meeting

pytestmark = pytest.mark.integration

LINES = [
    ("Speaker 1", "Priya will send the deck by Friday"),
    ("Speaker 1", "Priya will also call the vendor"),
    ("Speaker 1", "Priya will fix the dashboard soon"),
]
EXTRACT = {
    "action_points": [
        {"title": "Send the deck", "citations": ["S1"], "assignees": [{"name": "Priya"}],
         "deadline": {"stated_as": "by Friday", "citations": ["S1"]}},
        {"title": "Call the vendor", "citations": ["S2"], "assignees": [{"name": "Priya"}]},
        {"title": "Fix the dashboard", "citations": ["S3"], "assignees": [{"name": "Priya"}],
         "deadline": {"stated_as": "soon", "citations": ["S3"]}},
    ]
}  # fmt: skip
MEETING_DAY = date(2026, 10, 20)  # the helper's meeting: 2026-10-20 10:00 UTC (IST same day)


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, priya = make_actor("alice"), make_actor("priya")
    cid = meeting(sessions, alice, "Launch", 20, LINES)
    run_extraction(
        cid, sessions, LLMGateway(ActionsLLM(EXTRACT), PostgresSnapshotStore(sessions)), Settings()
    )
    with sessions() as db:
        points = {p.title: p.id for p in db.scalars(select(ActionPoint))}
    return {"alice": alice, "priya": priya, "cid": cid, **points}


def get(client: TestClient, world: dict, title: str, actor: Actor | None = None) -> dict:
    actor = actor or world["alice"]
    return client.get(f"/action-points/{world[title]}", headers=actor.headers).json()


def test_smriti_sets_a_labelled_pending_deadline_only_when_none_was_said(
    client: TestClient, world: dict
) -> None:
    deck = get(client, world, "Send the deck")["deadline"]
    assert (deck["source"], deck["acceptance"], deck["due_date"]) == (
        "stated",
        "binding",
        "2026-10-23",
    )
    vendor = get(client, world, "Call the vendor")["deadline"]
    assert (vendor["source"], vendor["acceptance"]) == ("smriti_set", "pending")
    assert vendor["due_date"] == (MEETING_DAY + timedelta(days=7)).isoformat()
    assert "Set by Smriti" in vendor["reason"] and "7 days" in vendor["reason"]
    # Said, but too vague for a date: kept as stated, and no default is added.
    vague = get(client, world, "Fix the dashboard")
    assert [(d["source"], d["stated_as"], d["due_date"]) for d in vague["deadline_history"]] == [
        ("stated", "soon", None)
    ]


def test_the_default_comes_from_config(
    monkeypatch: pytest.MonkeyPatch, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    monkeypatch.setattr(deadline_rules, "get_settings", lambda: Settings(default_deadline_days=3))
    bob = make_actor("bob")
    cid = meeting(sessions, bob, "Other", 21, [("Speaker 1", "Priya will also call the vendor")])
    extract = {"action_points": [EXTRACT["action_points"][1] | {"citations": ["S1"]}]}
    run_extraction(
        cid, sessions, LLMGateway(ActionsLLM(extract), PostgresSnapshotStore(sessions)), Settings()
    )
    with sessions() as db:
        row = db.scalars(select(ActionPointDeadline).join(ActionPoint).where(
            ActionPoint.origin_conversation_id == cid)).one()  # fmt: skip
    assert row.due_date == date(2026, 10, 24) and "3 days" in (row.reason or "")


def link_priya(sessions: sessionmaker[Session], world: dict) -> None:
    """Priya, the assignee named in the lines, is this Smriti user."""
    from smriti_backend.actions.models import ActionPointAssignee

    with sessions.begin() as db:
        db.execute(update(ActionPointAssignee).values(user_id=world["priya"].id))


def test_assignees_accept_or_change_and_every_change_is_audited(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    link_priya(sessions, world)
    alice, priya = world["alice"], world["priya"]
    url = f"/action-points/{world['Call the vendor']}/deadline"
    assert client.post(f"{url}/accept", headers=alice.headers).status_code == 403  # not an assignee
    accepted = client.post(f"{url}/accept", headers=priya.headers)
    assert accepted.status_code == 200
    deadline = accepted.json()["deadline"]
    assert (deadline["acceptance"], deadline["accepted_by"]) == ("accepted", str(priya.id))
    assert client.post(f"{url}/accept", headers=priya.headers).status_code == 409  # nothing pending

    changed = client.put(
        url, json={"due_date": "2026-11-05", "reason": "vendor is away"}, headers=priya.headers
    ).json()
    assert (
        changed["deadline"]["source"] == "manual"
        and changed["deadline"]["due_date"] == "2026-11-05"
    )
    # What the board shows: "changed by …", and where it came from.
    assert changed["deadline"]["set_by_name"] == "priya"
    assert changed["deadline_history"][1]["accepted_by_name"] == "priya"
    assert changed["origin_conversation_title"] == "Launch"
    assert [(d["source"], d["acceptance"], d["active"]) for d in changed["deadline_history"]] == [
        ("manual", "accepted", True),
        ("smriti_set", "changed", False),
    ]
    assert (
        client.put(url, json={"due_date": "2026-11-06"}, headers=alice.headers).status_code == 403
    )
    with sessions() as db:
        edits = [
            a.details for a in db.scalars(
                select(AuditLog).where(AuditLog.resource_type == "action_point",
                                       AuditLog.action == "edit").order_by(AuditLog.id)
            )
        ]  # fmt: skip
    assert [e["deadline"] for e in edits] == ["accepted", "changed"]
    assert edits[1]["source"] == {"from": "smriti_set", "to": "manual"}
    assert edits[1]["reason"] == "vendor is away"


def test_only_binding_or_accepted_deadlines_make_it_overdue(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    link_priya(sessions, world)
    past = date.today() - timedelta(days=3)
    with sessions.begin() as db:
        db.execute(
            update(ActionPointDeadline)
            .where(ActionPointDeadline.due_date.is_not(None))  # "soon" stays without a date
            .values(due_date=past)
        )
    # A pending deadline set by Smriti, even past: not overdue.
    assert get(client, world, "Call the vendor")["status"] == "open"
    # A stated (binding) one, past: overdue.
    assert get(client, world, "Send the deck")["status"] == "overdue"
    # Once the assignee accepts Smriti's deadline, it binds.
    client.post(f"/action-points/{world['Call the vendor']}/deadline/accept",
                headers=world["priya"].headers)  # fmt: skip
    assert get(client, world, "Call the vendor")["status"] == "overdue"
    overdue = client.get(
        "/action-points", params={"action_status": "overdue"}, headers=world["alice"].headers
    ).json()
    assert sorted(p["title"] for p in overdue) == ["Call the vendor", "Send the deck"]
    with sessions() as db:
        assert db.get(User, world["priya"].id) is not None
