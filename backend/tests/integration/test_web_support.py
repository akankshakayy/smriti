"""Endpoints the review web app relies on: user directory, share list, transcript
flags, and which transcript version is shown."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import (
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)

from .conftest import MakeActor, index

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
    assert client.get(f"/conversations/{cid}/shares", headers=admin.headers).status_code == 404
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

    assert (level(alice), level(viewer)) == ("owner", "viewer")
    # An admin sees it only through break-glass, and then read-only.
    assert client.get(f"/conversations/{cid}", headers=admin.headers).status_code == 404
    granted = client.post(
        "/admin/break-glass",
        json={"conversation_id": cid, "reason": "Investigating a reported transcript error"},
        headers=admin.headers,
    )
    assert granted.status_code == 201
    assert level(admin) == "viewer"


def add_versions(sessions: sessionmaker[Session], cid: str, *, diarized: bool) -> None:
    """A raw transcript with one segment, optionally diarized into two."""
    conversation_id = uuid.UUID(cid)
    with sessions.begin() as session:
        raw = Transcript(conversation_id=conversation_id, kind=TranscriptKind.RAW_ASR)
        session.add(raw)
        session.flush()
        raw_segment = TranscriptSegment(
            conversation_id=conversation_id,
            transcript_id=raw.id,
            source=TrackSource.MIC,
            start_ms=0,
            end_ms=4000,
            text="Budget final hai? Haan, budget final.",
        )
        session.add(raw_segment)
        if not diarized:
            return
        version = Transcript(
            conversation_id=conversation_id,
            kind=TranscriptKind.DIARIZED,
            derived_from_id=raw.id,
        )
        session.add(version)
        session.flush()
        session.add_all(
            TranscriptSegment(
                conversation_id=conversation_id,
                transcript_id=version.id,
                source_segment_id=raw_segment.id,
                source=TrackSource.MIC,
                speaker_label=label,
                start_ms=start,
                end_ms=start + 2000,
                text=text,
            )
            for start, label, text in [
                (0, "Speaker 1", "Budget final hai?"),
                (2000, "Speaker 2", "Haan, budget final."),
            ]
        )


def test_segments_and_search_show_the_current_version_only(
    client: TestClient, sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    alice = make_actor("alice")

    def create(title: str) -> str:
        body = {"title": title, "meeting_type": "in_room"}
        return client.post("/conversations", json=body, headers=alice.headers).json()["id"]

    diarized, raw_only = create("Diarized"), create("Raw only")
    add_versions(sessions, diarized, diarized=True)
    add_versions(sessions, raw_only, diarized=False)

    segments = client.get(f"/conversations/{diarized}/segments", headers=alice.headers).json()
    assert [(s["speaker_label"], s["text"]) for s in segments] == [
        ("Speaker 1", "Budget final hai?"),
        ("Speaker 2", "Haan, budget final."),
    ]
    assert len({s["source_segment_id"] for s in segments}) == 1

    [raw_segment] = client.get(f"/conversations/{raw_only}/segments", headers=alice.headers).json()
    assert (raw_segment["speaker_label"], raw_segment["source_segment_id"]) == (None, None)

    index(sessions, diarized)
    index(sessions, raw_only)
    found = client.get("/search", params={"q": "budget"}, headers=alice.headers).json()["results"]
    # The current version only: diarized lines (one chunk per speaker turn), raw where
    # there is nothing better; never both versions of the same meeting.
    assert sorted((r["conversation_id"], r["speakers"], r["text"]) for r in found) == sorted(
        [
            (diarized, ["Speaker 1"], "Budget final hai?"),
            (diarized, ["Speaker 2"], "Haan, budget final."),
            (raw_only, [], "Budget final hai? Haan, budget final."),
        ]
    )

    flags = {
        c["id"]: (c["has_transcript"], c["has_speakers"])
        for c in client.get("/conversations", headers=alice.headers).json()
    }
    assert flags == {diarized: (True, True), raw_only: (True, False)}
    one = client.get(f"/conversations/{diarized}", headers=alice.headers).json()
    assert one["has_speakers"] is True
