"""Suggested attendees when a meeting starts (plan 10.31): people from my recent
meetings I can open, then my workspaces; my organization only, never me."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.models import User
from smriti_backend.context.models import Workspace, WorkspaceMember, WorkspaceRole

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration


def create(client: TestClient, owner: Actor, *people: Actor) -> str:
    r = client.post(
        "/conversations",
        json={
            "title": "Synthetic",
            "meeting_type": "in_room",
            "attendees": [{"user_id": str(p.id)} for p in people] + [{"display_name": "A guest"}],
        },
        headers=owner.headers,
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_recent_co_attendees_first_then_workspace_colleagues(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, bob, carol, dave, erin, gone = (
        make_actor(n) for n in ("alice", "bob", "carol", "dave", "erin", "gone")
    )
    create(client, alice, bob, carol)
    create(client, alice, bob, gone)
    # Bob's meeting lists Alice and Erin, but Alice cannot open it: Erin is not offered.
    create(client, bob, alice, erin)
    with sessions.begin() as db:
        ws = Workspace(name="Lending")
        db.add(ws)
        db.flush()
        for person in (alice, dave):
            db.add(
                WorkspaceMember(workspace_id=ws.id, user_id=person.id, role=WorkspaceRole.MEMBER)
            )
        db.execute(update(User).where(User.id == gone.id).values(is_active=False))

    r = client.get("/users/suggested", headers=alice.headers)
    assert r.status_code == 200, r.text
    got: list[dict[str, Any]] = r.json()
    assert [(p["username"], p["shared_meetings"], p["workspace"]) for p in got] == [
        ("bob", 2, False),
        ("carol", 1, False),
        ("dave", 0, True),
    ]

    # Bob owns a meeting Alice attended without access, and owns none she can open.
    seen = [p["username"] for p in client.get("/users/suggested", headers=bob.headers).json()]
    assert "bob" not in seen and seen[:2] == ["alice", "erin"]
