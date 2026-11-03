"""The global layer (glossary, people: admin-managed, audited) and the workspace
layer (members only; a pinned meeting reaches only members who can open it)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration


def create_meeting(client: TestClient, actor: Actor, title: str = "Launch sync") -> str:
    response = client.post(
        "/conversations", json={"title": title, "meeting_type": "in_room"}, headers=actor.headers
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def audited(sessions: sessionmaker[Session], kind: str) -> list[AuditLog]:
    with sessions() as session:
        return list(session.scalars(select(AuditLog).where(AuditLog.resource_type == kind)))


def test_admins_manage_the_glossary_and_people(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    admin, alice = make_actor("root", Role.ADMIN), make_actor("alice")
    body = {
        "term": "AEPS",
        "aliases": ["AePS", " एईपीएस ", "AePS", ""],
        "expansion": "Aadhaar Enabled Payment System",
    }

    assert client.post("/admin/glossary", json=body, headers=alice.headers).status_code == 403
    created = client.post("/admin/glossary", json=body, headers=admin.headers)
    assert created.status_code == 201, created.text
    term = created.json()
    assert term["aliases"] == ["AePS", "एईपीएस"]  # trimmed, deduplicated, empties dropped
    assert client.post("/admin/glossary", json=body, headers=admin.headers).status_code == 409
    patched = client.patch(
        f"/admin/glossary/{term['id']}", json={"notes": "NPCI"}, headers=admin.headers
    )
    assert patched.json()["notes"] == "NPCI"
    assert [t["term"] for t in client.get("/admin/glossary", headers=admin.headers).json()] == [
        "AEPS"
    ]

    person = client.post(
        "/admin/people",
        json={"name": "Priya Sharma", "aliases": ["प्रिया", "Priya"], "role": "RM", "team": "North"},
        headers=admin.headers,
    ).json()
    assert person["aliases"] == ["प्रिया", "Priya"]
    assert client.delete(f"/admin/people/{person['id']}", headers=admin.headers).status_code == 204
    assert client.delete(f"/admin/glossary/{term['id']}", headers=admin.headers).status_code == 204

    assert [a.action.value for a in audited(sessions, "glossary_term")] == [
        "create",
        "edit",
        "delete",
    ]
    assert [a.action.value for a in audited(sessions, "person")] == ["create", "delete"]
    assert all(a.actor_user_id == admin.id for a in audited(sessions, "glossary_term"))


def test_workspaces_are_for_their_members(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    admin = make_actor("root", Role.ADMIN)
    alice, bob, mallory = make_actor("alice"), make_actor("bob"), make_actor("mallory")
    ws = client.post(
        "/admin/workspaces", json={"name": "North sales"}, headers=admin.headers
    ).json()
    for member in (alice, bob):
        assert (
            client.put(
                f"/admin/workspaces/{ws['id']}/members/{member.id}", json={}, headers=admin.headers
            ).status_code
            == 200
        )

    note = client.post(
        f"/workspaces/{ws['id']}/notes",
        json={"title": "Priorities", "body": "DMT volume first this quarter."},
        headers=alice.headers,
    )
    assert note.status_code == 201
    assert client.post(
        f"/workspaces/{ws['id']}/notes", json={"title": "x", "body": "y"}, headers=mallory.headers
    ).status_code == 404  # fmt: skip
    assert [w["name"] for w in client.get("/workspaces", headers=bob.headers).json()] == [
        "North sales"
    ]
    assert client.get("/workspaces", headers=mallory.headers).json() == []
    assert client.get(f"/workspaces/{ws['id']}", headers=mallory.headers).status_code == 404
    seen = client.get(f"/workspaces/{ws['id']}", headers=bob.headers).json()
    assert [n["body"] for n in seen["notes"]] == ["DMT volume first this quarter."]
    assert {m["user_id"] for m in seen["members"]} == {str(alice.id), str(bob.id)}

    assert (
        client.delete(
            f"/admin/workspaces/{ws['id']}/members/{bob.id}", headers=admin.headers
        ).status_code
        == 204
    )
    assert client.get(f"/workspaces/{ws['id']}", headers=bob.headers).status_code == 404  # at once
    assert {a.action.value for a in audited(sessions, "workspace")} >= {"create", "share", "read"}


def test_a_pinned_meeting_reaches_only_members_who_can_open_it(
    client: TestClient, make_actor: MakeActor
) -> None:
    admin, alice, bob = make_actor("root", Role.ADMIN), make_actor("alice"), make_actor("bob")
    ws = client.post("/admin/workspaces", json={"name": "Ops"}, headers=admin.headers).json()
    for member in (alice, bob):
        client.put(
            f"/admin/workspaces/{ws['id']}/members/{member.id}", json={}, headers=admin.headers
        )
    alices = create_meeting(client, alice)
    bobs = create_meeting(client, bob, "Bob's 1:1")

    def pin(actor: Actor, item_type: str, item_id: str) -> int:
        body = {"item_type": item_type, "item_id": item_id}
        return client.post(
            f"/workspaces/{ws['id']}/pins", json=body, headers=actor.headers
        ).status_code

    def pins_seen_by(actor: Actor) -> list[tuple[str, str]]:
        pins = client.get(f"/workspaces/{ws['id']}", headers=actor.headers).json()["pins"]
        return [(p["item_type"], p["item_id"]) for p in pins]

    # You can only pin what you can open.
    assert pin(alice, "conversation", bobs) == 404
    assert pin(alice, "conversation", alices) == 201
    assert pin(alice, "conversation", alices) == 409
    assert (
        pin(alice, "document", "share://policies/kyc.pdf") == 201
    )  # resolved by the indexer later

    # Pinning grants nothing: bob is a member but cannot open alice's meeting.
    assert pins_seen_by(alice) == [
        ("conversation", alices),
        ("document", "share://policies/kyc.pdf"),
    ]
    assert pins_seen_by(bob) == [("document", "share://policies/kyc.pdf")]
    # Once shared with him, he sees it.
    client.post(
        f"/conversations/{alices}/shares",
        json={"user_id": str(bob.id), "level": "viewer"},
        headers=alice.headers,
    )
    assert len(client.get(f"/workspaces/{ws['id']}", headers=bob.headers).json()["pins"]) == 2
