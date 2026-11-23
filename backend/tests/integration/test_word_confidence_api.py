"""Plan 14.1: the transcript API marks words the recognizer was unsure of, for raw
and diarized lines, in the text actually shown (redacted). Synthetic data only."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.confidence import SegmentWords
from smriti_backend.conversations.models import (
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)

from .conftest import MakeActor
from .test_summaries_api import create

pytestmark = pytest.mark.integration


def test_low_confidence_spans_for_raw_and_diarized_lines(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice = make_actor("alice")
    cid = create(client, alice)
    words = [
        [0, 400, " Priya", 0.95],
        [400, 800, " will", 0.3],
        [800, 1200, " call", 0.9],
        [1200, 3000, " 9876543210", 0.2],
        [3000, 3500, " today", 0.45],
    ]
    with sessions.begin() as db:
        raw = Transcript(conversation_id=cid, kind=TranscriptKind.RAW_ASR)
        db.add(raw)
        db.flush()
        seg = TranscriptSegment(
            conversation_id=cid,
            transcript_id=raw.id,
            source=TrackSource.MIC,
            start_ms=0,
            end_ms=3500,
            text="Priya will call 9876543210 today",
        )
        db.add(seg)
        db.flush()
        db.add(SegmentWords(segment_id=seg.id, transcript_id=raw.id, words=words))
    body = client.get(f"/conversations/{cid}/segments", headers=alice.headers).json()
    [line] = body
    assert line["text"] == "Priya will call [PHONE] today" and line["confidence_known"] is True
    assert line["low_confidence"] == [[6, 10, 0.3], [24, 29, 0.45]]  # the number is redacted
    raw_view = client.get(
        f"/conversations/{cid}/segments", params={"view": "raw"}, headers=alice.headers
    )
    assert [s[2] for s in raw_view.json()[0]["low_confidence"]] == [0.3, 0.2, 0.45]

    # A diarized line uses its raw segment's words within its own time range.
    with sessions.begin() as db:
        diarized = Transcript(
            conversation_id=cid, kind=TranscriptKind.DIARIZED, derived_from_id=raw.id
        )
        db.add(diarized)
        db.flush()
        db.add(
            TranscriptSegment(
                conversation_id=cid,
                transcript_id=diarized.id,
                source=TrackSource.MIC,
                speaker_label="Speaker 1",
                start_ms=0,
                end_ms=1200,
                text="Priya will call",
                source_segment_id=seg.id,
            )
        )
    [part] = client.get(f"/conversations/{cid}/segments", headers=alice.headers).json()
    assert part["low_confidence"] == [[6, 10, 0.3]]
    assert client.get("/settings/ui", headers=alice.headers).json() == {
        "low_confidence_threshold": 0.5
    }
