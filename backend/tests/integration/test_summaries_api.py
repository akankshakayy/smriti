"""GET /conversations/{id}/summary: the current version's summary, with citations,
behind conversation access control and audited."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import (
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem, SummaryItemKind

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration


def add_version(
    sessions: sessionmaker[Session], cid: str, kind: TranscriptKind
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    with sessions.begin() as session:
        transcript = Transcript(conversation_id=uuid.UUID(cid), kind=kind)
        session.add(transcript)
        session.flush()
        segments = [
            TranscriptSegment(
                conversation_id=uuid.UUID(cid),
                transcript_id=transcript.id,
                source=TrackSource.MIC,
                start_ms=i * 1000,
                end_ms=i * 1000 + 900,
                text=text,
            )
            for i, text in enumerate(["Launch in March.", "Priya sends the deck Friday."])
        ]
        session.add_all(segments)
        session.flush()
        return transcript.id, [s.id for s in segments]


def add_summary(
    sessions: sessionmaker[Session], cid: str, transcript_id: uuid.UUID, segs: list[uuid.UUID]
) -> uuid.UUID:
    with sessions.begin() as session:
        summary = Summary(
            conversation_id=uuid.UUID(cid),
            transcript_id=transcript_id,
            model="fake-llm",
            prompt_version="summary-v1",
            raw_output_key="conversations/x/summaries/y/llm.json",
        )
        session.add(summary)
        session.flush()
        items = [
            (SummaryItemKind.POINT, "Launch planning", None, None, [segs[0], segs[1]]),
            (SummaryItemKind.DECISION, "Launch in March", None, None, [segs[0]]),
            (SummaryItemKind.COMMITMENT, "Send the deck", "Priya", "Friday", [segs[1]]),
        ]
        for position, (kind, text, owner, due, cites) in enumerate(items):
            item = SummaryItem(
                summary_id=summary.id,
                conversation_id=uuid.UUID(cid),
                kind=kind,
                position=position,
                text=text,
                owner=owner,
                due=due,
            )
            session.add(item)
            session.flush()
            session.add_all(
                SummaryCitation(item_id=item.id, segment_id=seg, position=i)
                for i, seg in enumerate(cites)
            )
        return summary.id


def create(client: TestClient, actor: Actor) -> str:
    response = client.post(
        "/conversations", json={"title": "Launch", "meeting_type": "in_room"}, headers=actor.headers
    )
    return response.json()["id"]


def test_summary_of_the_current_version_with_citations(
    client: TestClient, sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    alice = make_actor("alice")
    cid = create(client, alice)
    raw_id, raw_segs = add_version(sessions, cid, TranscriptKind.RAW_ASR)

    # Nothing yet: null, not an error.
    empty = client.get(f"/conversations/{cid}/summary", headers=alice.headers)
    assert (empty.status_code, empty.json()) == (200, None)
    assert client.get(f"/conversations/{cid}", headers=alice.headers).json()["has_summary"] is False

    add_summary(sessions, cid, raw_id, raw_segs)
    assert client.get(f"/conversations/{cid}", headers=alice.headers).json()["has_summary"] is True
    body = client.get(f"/conversations/{cid}/summary", headers=alice.headers).json()
    assert body["transcript_id"] == str(raw_id)
    assert [
        (i["kind"], i["text"], i["owner"], i["due"], i["citations"]) for i in body["items"]
    ] == [
        ("point", "Launch planning", None, None, [str(raw_segs[0]), str(raw_segs[1])]),
        ("decision", "Launch in March", None, None, [str(raw_segs[0])]),
        ("commitment", "Send the deck", "Priya", "Friday", [str(raw_segs[1])]),
    ]

    # A newer version without a summary yet: the old one is not shown, since its
    # citations point at lines the transcript view no longer shows.
    diarized_id, diarized_segs = add_version(sessions, cid, TranscriptKind.DIARIZED)
    assert client.get(f"/conversations/{cid}/summary", headers=alice.headers).json() is None
    listed = client.get("/conversations", headers=alice.headers).json()
    assert [c["has_summary"] for c in listed] == [False]

    summary_id = add_summary(sessions, cid, diarized_id, diarized_segs)
    body = client.get(f"/conversations/{cid}/summary", headers=alice.headers).json()
    assert body["id"] == str(summary_id)
    assert body["items"][0]["citations"] == [str(s) for s in diarized_segs]

    with sessions() as session:
        entries = session.scalars(
            select(AuditLog).where(AuditLog.resource_type == "summary").order_by(AuditLog.id)
        ).all()
    assert [e.details["found"] for e in entries] == [False, True, False, True]
    assert entries[-1].resource_id == str(summary_id)
    assert entries[-1].actor_user_id == alice.id


def test_summary_follows_conversation_access(
    client: TestClient, sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    alice = make_actor("alice")
    bob = make_actor("bob")
    stranger = make_actor("sam")
    admin = make_actor("ada", Role.ADMIN)
    cid = create(client, alice)
    raw_id, segs = add_version(sessions, cid, TranscriptKind.RAW_ASR)
    add_summary(sessions, cid, raw_id, segs)
    client.post(
        f"/conversations/{cid}/shares",
        json={"user_id": str(bob.id), "level": "viewer"},
        headers=alice.headers,
    )

    assert client.get(f"/conversations/{cid}/summary", headers=bob.headers).status_code == 200
    # Admins only through break-glass (test_break_glass.py).
    assert client.get(f"/conversations/{cid}/summary", headers=admin.headers).status_code == 404
    assert client.get(f"/conversations/{cid}/summary", headers=stranger.headers).status_code == 404
    assert client.get(f"/conversations/{cid}/summary").status_code == 401
