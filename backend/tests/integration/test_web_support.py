"""Endpoints the review web app relies on: user directory, share list, transcript flag."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import Transcript, TranscriptKind

from .conftest import MakeActor

pytestmark = pytest.mark.integration


def test_directory_finds_active_users_only(
    client: TestClient, sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    alice = make_actor("alice")
    make_actor("bob")
    gone = make_actor("bobby")
    with sessions.begin() as session:
        session.get(User, gone.id).is_active = False  # type: ignore[union-attr]

    response = client.get("/users", params={"q": "BOB"}, headers=alice.headers)

    assert response.status_code == 200
    assert [u["username"] for u in response.json()] == ["bob"]
    assert set(response.json()[0]) == {"id", "username", "display_name"}
    with sessions() as session:
        entry = session.scalars(
            select(AuditLog).where(AuditLog.resource_type == "user_directory")
        ).one()
    assert entry.details == {"query": "BOB", "count": 1}


def test_directory_needs_login(client: TestClient) -> None:
    assert client.get("/users", params={"q": "a"}).status_code == 401


def test_owner_lists_shares_others_cannot(client: TestClient, make_actor: MakeActor) -> None:
    alice = make_actor("alice")
    bob = make_actor("bob")
    stranger = make_actor("sam")
    admin = make_actor("ada", Role.ADMIN)
    created = client.post(
        "/conversations", json={"title": "Plan", "meeting_type": "in_room"}, headers=alice.headers
    )
    cid = created.json()["id"]
    client.post(
        f"/conversations/{cid}/shares",
        json={"user_id": str(bob.id), "level": "editor"},
        headers=alice.headers,
    )

    listed = client.get(f"/conversations/{cid}/shares", headers=alice.headers)

    assert listed.status_code == 200
    [share] = listed.json()
    assert (share["username"], share["level"]) == ("bob", "editor")
    assert client.get(f"/conversations/{cid}/shares", headers=bob.headers).status_code == 403
    assert client.get(f"/conversations/{cid}/shares", headers=admin.headers).status_code == 403
    assert client.get(f"/conversations/{cid}/shares", headers=stranger.headers).status_code == 404


def test_has_transcript_flag(
    client: TestClient, sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    alice = make_actor("alice")
    created = client.post(
        "/conversations", json={"title": "Plan", "meeting_type": "in_room"}, headers=alice.headers
    )
    cid = created.json()["id"]
    assert created.json()["has_transcript"] is False

    with sessions.begin() as session:
        session.add(Transcript(conversation_id=uuid.UUID(cid), kind=TranscriptKind.RAW_ASR))

    one = client.get(f"/conversations/{cid}", headers=alice.headers).json()
    listed = client.get("/conversations", headers=alice.headers).json()
    assert one["has_transcript"] is True
    assert [c["has_transcript"] for c in listed] == [True]


def test_my_access_reports_the_callers_level(client: TestClient, make_actor: MakeActor) -> None:
    alice = make_actor("alice")
    viewer = make_actor("victor")
    admin = make_actor("ada", Role.ADMIN)
    created = client.post(
        "/conversations", json={"title": "Plan", "meeting_type": "in_room"}, headers=alice.headers
    )
    cid = created.json()["id"]
    client.post(
        f"/conversations/{cid}/shares",
        json={"user_id": str(viewer.id), "level": "viewer"},
        headers=alice.headers,
    )

    def level(actor: object) -> str:
        return client.get(f"/conversations/{cid}", headers=actor.headers).json()["my_access"]  # type: ignore[attr-defined]

    assert (level(alice), level(viewer), level(admin)) == ("owner", "viewer", "editor")
