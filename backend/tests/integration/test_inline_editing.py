"""Plan 14.3: people with edit rights correct transcript lines and summary items in
place. Lines get a corrected version (raw untouched); every edit is audited and sent
as telemetry with before/after and edit distance. Synthetic data only."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.conversations.corrections import SegmentCorrection
from smriti_backend.conversations.models import Transcript, TranscriptKind, TranscriptSegment
from smriti_backend.jobs.models import Job
from smriti_backend.summaries.models import SummaryItem
from smriti_backend.telemetry import TelemetryWriter, get_telemetry
from smriti_backend.telemetry.models import TelemetryEvent

from .conftest import Actor, MakeActor
from .test_summaries_api import add_summary, add_version, create

pytestmark = pytest.mark.integration


@pytest.fixture
def writer(client: TestClient, sessions: sessionmaker[Session]) -> Iterator[TelemetryWriter]:
    w = TelemetryWriter(sessions, flush_seconds=3600, batch_size=1000, max_buffer=1000)
    client.app.dependency_overrides[get_telemetry] = lambda: w  # type: ignore[attr-defined]
    yield w
    w.stop()


def share(client: TestClient, owner: Actor, cid: str, who: Actor, level: str) -> None:
    r = client.post(
        f"/conversations/{cid}/shares",
        json={"user_id": str(who.id), "level": level},
        headers=owner.headers,
    )
    assert r.status_code in (200, 201), r.text


def events(sessions: sessionmaker[Session], kind: str) -> list[TelemetryEvent]:
    with sessions() as db:
        return list(db.scalars(select(TelemetryEvent).where(TelemetryEvent.event_type == kind)))


def test_a_line_correction_is_a_new_version_and_raw_stays(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    writer: TelemetryWriter,
) -> None:
    alice, edith, victor = make_actor("alice"), make_actor("edith"), make_actor("victor")
    cid = create(client, alice)
    raw_id, segs = add_version(sessions, cid, TranscriptKind.RAW_ASR)
    add_summary(sessions, cid, raw_id, segs)
    share(client, alice, cid, edith, "editor")
    share(client, alice, cid, victor, "viewer")
    line = f"/conversations/{cid}/segments/{segs[0]}"

    # Viewers can't correct, and can't read the unredacted text to correct.
    assert client.patch(line, json={"text": "x"}, headers=victor.headers).status_code == 403
    assert client.get(f"{line}/editable", headers=victor.headers).status_code == 403
    assert (
        client.get(f"{line}/editable", headers=edith.headers).json()["text"] == "Launch in March."
    )

    new = "Launch in April, call 9876543210."
    r = client.patch(line, json={"text": new}, headers=edith.headers)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "segment_id": str(segs[0]),
        "text": "Launch in April, call [PHONE].",
        "edited": True,
        "changed": True,
    }
    # Same text again: nothing new.
    assert client.patch(line, json={"text": new}, headers=edith.headers).json()["changed"] is False

    shown = client.get(f"/conversations/{cid}/segments", headers=victor.headers).json()
    assert [(s["text"], s["edited"]) for s in shown] == [
        ("Launch in April, call [PHONE].", True),
        ("Priya sends the deck Friday.", False),
    ]
    raw_view = client.get(
        f"/conversations/{cid}/segments", params={"view": "raw"}, headers=alice.headers
    ).json()
    assert raw_view[0]["text"] == new
    # Citations still resolve: the summary is unchanged and still the current one.
    assert client.get(f"/conversations/{cid}/summary", headers=victor.headers).json() is not None
    assert (
        client.get(
            "/sources", params={"segment_ids": [str(segs[0])]}, headers=victor.headers
        ).json()[0]["text"]
        == "Launch in April, call [PHONE]."
    )

    with sessions() as db:
        assert db.get(TranscriptSegment, segs[0]).text == "Launch in March."  # raw untouched
        [version] = db.scalars(
            select(Transcript).where(Transcript.kind == TranscriptKind.CORRECTED)
        ).all()
        assert version.derived_from_id == raw_id
        [row] = db.scalars(select(SegmentCorrection)).all()
        assert (row.before_text, row.text, row.transcript_id) == (
            "Launch in March.",
            new,
            version.id,
        )
        assert (
            db.scalars(
                select(Job).where(Job.stage == "index", Job.conversation_id == uuid.UUID(cid))
            ).first()
            is not None
        )  # search re-indexed with the new words
        audit = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "transcript_line", AuditLog.action == "edit"
            )
        ).one()
        assert "9876543210" not in str(audit.details)
        corr_id = row.id
    with pytest.raises(DBAPIError), sessions.begin() as db:
        db.execute(text("UPDATE segment_corrections SET text = 'x' WHERE id = :i"), {"i": corr_id})

    writer.flush()
    [event] = events(sessions, "transcript_edited")
    assert event.user_id == edith.id
    assert (event.before_text, event.after_text) == (
        "Launch in March.",
        "Launch in April, call [PHONE].",
    )  # redacted: no PII in telemetry
    assert event.edit_distance and event.edit_distance > 0

    # A line not in the current version is 404.
    assert (
        client.patch(
            f"/conversations/{cid}/segments/{uuid.uuid4()}",
            json={"text": "x"},
            headers=alice.headers,
        ).status_code
        == 404
    )


def test_summary_items_are_corrected_in_place(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    writer: TelemetryWriter,
) -> None:
    alice, victor = make_actor("alice"), make_actor("victor")
    cid = create(client, alice)
    raw_id, segs = add_version(sessions, cid, TranscriptKind.RAW_ASR)
    add_summary(sessions, cid, raw_id, segs)
    share(client, alice, cid, victor, "viewer")
    items = client.get(f"/conversations/{cid}/summary", headers=alice.headers).json()["items"]
    decision = next(i for i in items if i["kind"] == "decision")
    url = f"/conversations/{cid}/summary/items/{decision['id']}"

    assert client.patch(url, json={"text": "x"}, headers=victor.headers).status_code == 403
    r = client.patch(url, json={"text": "Launch in April; ask 9876543210"}, headers=alice.headers)
    assert r.status_code == 200, r.text
    assert r.json()["text"] == "Launch in April; ask [PHONE]" and r.json()["changed"] is True

    after = client.get(f"/conversations/{cid}/summary", headers=victor.headers).json()["items"]
    fixed = next(i for i in after if i["id"] == decision["id"])
    assert fixed["text"] == "Launch in April; ask [PHONE]" and fixed["edited"] is True
    assert fixed["citations"] == decision["citations"]  # evidence unchanged
    with sessions() as db:
        assert db.get(SummaryItem, uuid.UUID(decision["id"])).text == "Launch in March"

    writer.flush()
    [event] = events(sessions, "summary_item_edited")
    assert (event.before_text, event.after_text) == (
        "Launch in March",
        "Launch in April; ask [PHONE]",
    )
    assert event.edit_distance and event.edit_distance > 0

    # Items hidden as unsupported can't be edited (they aren't shown).
    with sessions.begin() as db:
        db.get(SummaryItem, uuid.UUID(decision["id"])).verdict = "unsupported"
    assert client.patch(url, json={"text": "y"}, headers=alice.headers).status_code == 404
