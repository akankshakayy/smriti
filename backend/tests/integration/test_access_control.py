"""A user must never read, list or search a conversation they have no access to.

Admins are the exception: they can view and edit (not share) every conversation.
"""

import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.audit.models import AuditLog, AuditOutcome
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import (
    Conversation,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)

from .conftest import Actor, MakeActor, index

pytestmark = pytest.mark.integration

SECRET_WORD = "zanzibar"


@dataclass(frozen=True)
class World:
    alice: Actor  # owns the conversation
    bob: Actor  # ordinary member, no access
    carol: Actor  # admin: may view and edit everything, not share
    dave: Actor  # another member, no access
    conversation_id: uuid.UUID
    segment_id: uuid.UUID


@pytest.fixture
def world(client: TestClient, sessions: sessionmaker[Session], make_actor: MakeActor) -> World:
    alice = make_actor("alice")
    bob = make_actor("bob")
    carol = make_actor("carol", Role.ADMIN)
    dave = make_actor("dave")

    created = client.post(
        "/conversations",
        json={"title": "Board meeting", "meeting_type": "online"},
        headers=alice.headers,
    )
    assert created.status_code == 201
    conversation_id = uuid.UUID(created.json()["id"])
    with sessions.begin() as session:
        transcript = Transcript(conversation_id=conversation_id, kind=TranscriptKind.RAW_ASR)
        session.add(transcript)
        session.flush()
        segment = TranscriptSegment(
            conversation_id=conversation_id,
            transcript_id=transcript.id,
            speaker_label="SPEAKER_1",
            start_ms=0,
            end_ms=4000,
            text=f"The {SECRET_WORD} acquisition closes next quarter.",
        )
        session.add(segment)
        session.flush()
        segment_id = segment.id
    index(sessions, conversation_id)
    return World(alice, bob, carol, dave, conversation_id, segment_id)


def can_read(client: TestClient, world: World, actor: Actor) -> bool:
    response = client.get(f"/conversations/{world.conversation_id}", headers=actor.headers)
    assert response.status_code in (200, 404), response.text
    return response.status_code == 200


def can_read_segments(client: TestClient, world: World, actor: Actor) -> bool:
    url = f"/conversations/{world.conversation_id}/segments"
    response = client.get(url, headers=actor.headers)
    assert response.status_code in (200, 404), response.text
    return response.status_code == 200


def listed_ids(client: TestClient, actor: Actor) -> set[str]:
    response = client.get("/conversations", headers=actor.headers)
    assert response.status_code == 200
    return {c["id"] for c in response.json()}


def search_hits(client: TestClient, actor: Actor, query: str = SECRET_WORD) -> list[dict]:
    response = client.get("/search", params={"q": query}, headers=actor.headers)
    assert response.status_code == 200
    return response.json()["results"]


def share(client: TestClient, world: World, by: Actor, to: Actor, level: str = "viewer") -> int:
    response = client.post(
        f"/conversations/{world.conversation_id}/shares",
        json={"user_id": str(to.id), "level": level},
        headers=by.headers,
    )
    return response.status_code


# --- owner sanity check: the data is reachable at all ------------------------


def test_owner_can_read_list_and_search(client: TestClient, world: World) -> None:
    assert can_read(client, world, world.alice)
    assert can_read_segments(client, world, world.alice)
    assert str(world.conversation_id) in listed_ids(client, world.alice)
    hits = search_hits(client, world.alice)
    assert [h["segment_ids"] for h in hits] == [[str(world.segment_id)]]


# --- users without access ----------------------------------------------------


@pytest.mark.parametrize("who", ["bob", "dave"])
def test_user_without_access_cannot_read(client: TestClient, world: World, who: str) -> None:
    actor: Actor = getattr(world, who)

    assert not can_read(client, world, actor)
    assert not can_read_segments(client, world, actor)


@pytest.mark.parametrize("who", ["bob", "dave"])
def test_user_without_access_cannot_list(client: TestClient, world: World, who: str) -> None:
    assert str(world.conversation_id) not in listed_ids(client, getattr(world, who))


@pytest.mark.parametrize("who", ["bob", "dave"])
def test_user_without_access_cannot_search(client: TestClient, world: World, who: str) -> None:
    actor: Actor = getattr(world, who)

    assert search_hits(client, actor) == []
    # Wildcards must not widen the search past the access filter either.
    assert search_hits(client, actor, "%%") == []


def test_missing_and_forbidden_look_the_same(client: TestClient, world: World) -> None:
    forbidden = client.get(f"/conversations/{world.conversation_id}", headers=world.bob.headers)
    missing = client.get(f"/conversations/{uuid.uuid4()}", headers=world.bob.headers)

    assert forbidden.status_code == missing.status_code == 404
    assert forbidden.json() == missing.json()


def test_unauthenticated_requests_are_rejected(client: TestClient, world: World) -> None:
    for url in [
        "/conversations",
        f"/conversations/{world.conversation_id}",
        f"/conversations/{world.conversation_id}/segments",
        f"/search?q={SECRET_WORD}",
    ]:
        assert client.get(url).status_code == 401, url
        bad = {"Authorization": "Bearer not-a-token"}
        assert client.get(url, headers=bad).status_code == 401, url


def test_query_helper_filters_in_sql(world: World, sessions: sessionmaker[Session]) -> None:
    """The helper itself, below the API: bob's scoped query returns no rows at all."""
    with sessions() as session:
        bob = session.get(User, world.bob.id)
        alice = session.get(User, world.alice.id)
        carol = session.get(User, world.carol.id)
        assert bob is not None and alice is not None and carol is not None
        stmt = select(TranscriptSegment)
        col = TranscriptSegment.conversation_id

        assert session.scalars(restrict_to_accessible(stmt, bob, col)).all() == []
        assert len(session.scalars(restrict_to_accessible(stmt, alice, col)).all()) == 1
        assert len(session.scalars(restrict_to_accessible(stmt, carol, col)).all()) == 1
        # Admins can edit everything, but owner-level actions (sharing) stay with the owner.
        editable = restrict_to_accessible(stmt, carol, col, AccessLevel.EDITOR)
        assert len(session.scalars(editable).all()) == 1
        owned = restrict_to_accessible(stmt, carol, col, AccessLevel.OWNER)
        assert session.scalars(owned).all() == []
        convs = restrict_to_accessible(select(Conversation), bob, Conversation.id)
        assert session.scalars(convs).all() == []


def test_denied_access_is_audited(
    client: TestClient, world: World, sessions: sessionmaker[Session]
) -> None:
    can_read(client, world, world.bob)

    with sessions() as session:
        denied = session.scalars(
            select(AuditLog).where(
                AuditLog.actor_user_id == world.bob.id,
                AuditLog.outcome == AuditOutcome.DENIED,
            )
        ).all()
    assert [(e.resource_type, e.resource_id) for e in denied] == [
        ("conversation", str(world.conversation_id))
    ]


# --- admins ------------------------------------------------------------------


def test_admin_can_read_list_and_search_everything(client: TestClient, world: World) -> None:
    assert can_read(client, world, world.carol)
    assert can_read_segments(client, world, world.carol)
    assert str(world.conversation_id) in listed_ids(client, world.carol)
    assert [h["segment_ids"] for h in search_hits(client, world.carol)] == [[str(world.segment_id)]]


def test_admin_reads_are_audited(
    client: TestClient, world: World, sessions: sessionmaker[Session]
) -> None:
    can_read(client, world, world.carol)

    with sessions() as session:
        reads = session.scalars(
            select(AuditLog).where(
                AuditLog.actor_user_id == world.carol.id,
                AuditLog.resource_id == str(world.conversation_id),
                AuditLog.outcome == AuditOutcome.SUCCESS,
            )
        ).all()
    assert len(reads) == 1


def test_demoted_admin_loses_access_immediately(
    client: TestClient, world: World, make_actor: MakeActor
) -> None:
    other_admin = make_actor("root", Role.ADMIN)
    response = client.patch(
        f"/admin/users/{world.carol.id}", json={"role": "member"}, headers=other_admin.headers
    )
    assert response.status_code == 200

    assert not can_read(client, world, world.carol)
    assert str(world.conversation_id) not in listed_ids(client, world.carol)
    assert search_hits(client, world.carol) == []


# --- sharing grants and revokes access ---------------------------------------


def test_sharing_grants_then_revoking_removes_access(client: TestClient, world: World) -> None:
    assert share(client, world, world.alice, world.bob) == 200

    assert can_read(client, world, world.bob)
    assert str(world.conversation_id) in listed_ids(client, world.bob)
    assert len(search_hits(client, world.bob)) == 1
    assert not can_read(client, world, world.dave)  # only bob was granted

    url = f"/conversations/{world.conversation_id}/shares/{world.bob.id}"
    assert client.delete(url, headers=world.alice.headers).status_code == 204

    assert not can_read(client, world, world.bob)
    assert str(world.conversation_id) not in listed_ids(client, world.bob)
    assert search_hits(client, world.bob) == []


def test_only_the_owner_can_share(client: TestClient, world: World) -> None:
    # No access at all: indistinguishable from a missing conversation.
    assert share(client, world, world.bob, world.dave) == 404
    # Viewer, editor and admin can see it, but cannot pass it on.
    assert share(client, world, world.alice, world.bob, "editor") == 200
    assert share(client, world, world.bob, world.dave) == 403
    assert share(client, world, world.carol, world.dave) == 403
    assert not can_read(client, world, world.dave)


def test_cannot_share_ownership(client: TestClient, world: World) -> None:
    assert share(client, world, world.alice, world.bob, AccessLevel.OWNER.value) == 422


def test_deactivated_user_loses_access_immediately(
    client: TestClient, world: World, sessions: sessionmaker[Session]
) -> None:
    assert share(client, world, world.alice, world.bob) == 200
    assert can_read(client, world, world.bob)

    response = client.patch(
        f"/admin/users/{world.bob.id}", json={"is_active": False}, headers=world.carol.headers
    )
    assert response.status_code == 200

    url = f"/conversations/{world.conversation_id}"
    assert client.get(url, headers=world.bob.headers).status_code == 401
