"""Plan 14.2: GET /sources returns the cited lines with speaker and time, redacted,
in the order asked, only from meetings the caller may open; audited. Synthetic data."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.conversations.models import (
    SpeakerName,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)

from .conftest import MakeActor
from .test_summaries_api import create

pytestmark = pytest.mark.integration


def _segments(sessions: sessionmaker[Session], cid: object) -> list[str]:
    with sessions.begin() as db:
        t = Transcript(conversation_id=cid, kind=TranscriptKind.DIARIZED)
        db.add(t)
        db.flush()
        segs = [
            TranscriptSegment(
                conversation_id=cid,
                transcript_id=t.id,
                source=TrackSource.SYSTEM,
                speaker_label="Speaker 2",
                start_ms=65_000,
                end_ms=70_000,
                text="Call me on 9876543210 about the launch",
            ),
            TranscriptSegment(
                conversation_id=cid,
                transcript_id=t.id,
                source=TrackSource.MIC,
                speaker_label="Me",
                start_ms=1_000,
                end_ms=2_000,
                text="Sounds good",
            ),
        ]
        db.add_all(segs)
        db.add(SpeakerName(conversation_id=cid, speaker_label="Speaker 2", display_name="Ravi"))
        db.flush()
        return [str(s.id) for s in segs]


def test_sources_lines_redacted_ordered_and_permission_checked(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, bob = make_actor("alice"), make_actor("bob")
    mine = _segments(sessions, create(client, alice))
    theirs = _segments(sessions, create(client, bob))

    r = client.get(
        "/sources", params={"segment_ids": [mine[1], theirs[0], mine[0]]}, headers=alice.headers
    )
    assert r.status_code == 200
    lines = r.json()
    assert [x["segment_id"] for x in lines] == [mine[1], mine[0]]  # bob's line left out
    first, second = lines
    assert first["speaker"] == "Me" and first["source"] == "mic"
    assert second["speaker"] == "Ravi"  # the confirmed display name
    assert second["text"] == "Call me on [PHONE] about the launch"
    assert second["start_ms"] == 65_000 and second["conversation_title"] == "Launch"

    with sessions() as db:
        entry = db.scalars(select(AuditLog).where(AuditLog.resource_type == "sources")).one()
        assert entry.details["asked"] == 3 and len(entry.details["shown"]) == 2

    assert client.get("/sources", headers=alice.headers).status_code == 422
