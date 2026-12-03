"""Continue an interrupted recording, or add audio (plan 10.22): the owner opens a new
part, records or uploads it, and `complete` queues the transcription of the new part
only; with nothing added the meeting closes again as it was."""

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.jobs import Job, JobStatus
from smriti_backend.recordings.models import AudioTrack

from .conftest import Actor, MakeActor
from .test_recordings import MIC_AUDIO, SYSTEM_AUDIO, complete, create, storage_root, upload

pytestmark = pytest.mark.integration

__all__ = ["storage_root"]  # the fixture, re-used


def continue_(client: TestClient, actor: Actor, cid: str) -> object:
    return client.post(f"/conversations/{cid}/recording/continue", headers=actor.headers)


def transcribe_jobs(sessions: sessionmaker[Session], cid: str) -> list[Job]:
    with sessions() as db:
        return list(
            db.scalars(
                select(Job)
                .where(Job.stage == "transcribe", Job.conversation_id == cid)
                .order_by(Job.created_at)
            ).all()
        )


@pytest.fixture
def owner(make_actor: MakeActor, storage_root: Path) -> Actor:
    return make_actor("alice")


def finished_meeting(client: TestClient, owner: Actor, meeting_type: str = "online") -> str:
    cid = create(client, owner, meeting_type)
    assert upload(client, owner, cid, "mic", MIC_AUDIO).status_code == 201
    if meeting_type == "online":
        assert upload(client, owner, cid, "system", SYSTEM_AUDIO).status_code == 201
    assert complete(client, owner, cid).status_code == 200
    return cid


def test_owner_adds_audio_as_a_new_part(
    client: TestClient, owner: Actor, sessions: sessionmaker[Session]
) -> None:
    cid = finished_meeting(client, owner)

    opened = continue_(client, owner, cid)
    assert opened.status_code == 200, opened.text  # type: ignore[attr-defined]
    assert opened.json() == {"conversation_id": cid, "recording_parts": 2, "part": 1}  # type: ignore[attr-defined]
    meeting = client.get(f"/conversations/{cid}", headers=owner.headers).json()
    assert meeting["recording_parts"] == 2
    assert meeting["recording_completed_at"] is None
    assert meeting["recording_consent_at"] is None  # the notice is confirmed again

    # The same source again, now in part 1; a later part needs only one track.
    added = upload(client, owner, cid, "mic", b"RIFF....WAVEfmt more-mic")
    assert added.status_code == 201, added.text
    assert added.json()["part"] == 1
    assert upload(client, owner, cid, "mic", b"again").status_code == 409
    done = complete(client, owner, cid)
    assert done.status_code == 200, done.text
    assert done.json()["recording_parts"] == 2
    assert done.json()["job_id"] is not None
    assert len(transcribe_jobs(sessions, cid)) == 2

    tracks = client.get(f"/conversations/{cid}/tracks", headers=owner.headers).json()
    assert [(t["source"], t["part"]) for t in tracks] == [("mic", 0), ("system", 0), ("mic", 1)]
    with sessions() as db:
        first, later = db.scalars(
            select(AudioTrack).where(AudioTrack.source == "mic").order_by(AudioTrack.part)
        ).all()
        assert first.storage_key != later.storage_key
        events = [
            row.details
            for row in db.scalars(select(AuditLog).where(AuditLog.resource_type == "conversation"))
        ]
    assert {"recording_continued": True, "part": 1} in events


def test_nothing_added_closes_the_meeting_again(
    client: TestClient, owner: Actor, sessions: sessionmaker[Session]
) -> None:
    cid = finished_meeting(client, owner, "in_room")
    assert continue_(client, owner, cid).status_code == 200  # type: ignore[attr-defined]

    closed = complete(client, owner, cid)

    assert closed.status_code == 200
    assert closed.json()["job_id"] is None
    assert closed.json()["recording_parts"] == 1
    meeting = client.get(f"/conversations/{cid}", headers=owner.headers).json()
    assert meeting["recording_completed_at"] is not None
    assert len(transcribe_jobs(sessions, cid)) == 1


def test_only_the_owner_continues_a_finished_recording(
    client: TestClient, owner: Actor, make_actor: MakeActor
) -> None:
    editor = make_actor("edith")
    stranger = make_actor("sam")
    cid = create(client, owner, "in_room")
    client.post(
        f"/conversations/{cid}/shares",
        json={"user_id": str(editor.id), "level": "editor"},
        headers=owner.headers,
    )
    # Still open: nothing to continue.
    assert continue_(client, owner, cid).status_code == 409  # type: ignore[attr-defined]
    upload(client, owner, cid, "mic")
    complete(client, owner, cid)

    assert continue_(client, editor, cid).status_code == 403  # type: ignore[attr-defined]
    assert continue_(client, stranger, cid).status_code == 404  # type: ignore[attr-defined]
    assert continue_(client, owner, cid).status_code == 200  # type: ignore[attr-defined]
    assert continue_(client, owner, cid).status_code == 409  # type: ignore[attr-defined]


def test_recording_a_new_part_needs_the_notice_again(
    client: TestClient, owner: Actor, sessions: sessionmaker[Session]
) -> None:
    cid = finished_meeting(client, owner, "in_room")
    continue_(client, owner, cid)
    data = b"webm-chunk-of-part-1"

    def put() -> object:
        return client.put(
            f"/conversations/{cid}/tracks/mic/chunks/0",
            content=data,
            headers={**owner.headers, "Content-Type": "audio/webm",
                     "X-Chunk-SHA256": hashlib.sha256(data).hexdigest()},
        )  # fmt: skip

    assert put().status_code == 428  # type: ignore[attr-defined]
    client.post(
        f"/conversations/{cid}/recording/consent",
        json={"participants_informed": True, "notice_version": "web-recorder-1"},
        headers=owner.headers,
    )
    assert put().status_code == 200  # type: ignore[attr-defined]
    chunks = client.get(f"/conversations/{cid}/tracks/mic/chunks", headers=owner.headers).json()
    # The part's own chunks, from index 0; the first part's track does not count.
    assert (chunks["next_index"], chunks["finalized"]) == (1, False)
    final = client.post(
        f"/conversations/{cid}/tracks/mic/chunks/finalize",
        json={"chunk_count": 1, "content_type": "audio/webm"},
        headers=owner.headers,
    )
    assert final.status_code == 201, final.text
    assert final.json()["part"] == 1
    assert complete(client, owner, cid).json()["job_id"] is not None
    with sessions() as db:
        assert db.scalar(select(Job.status).where(Job.stage == "transcribe").limit(1)) in (
            JobStatus.PENDING,
            JobStatus.SUCCEEDED,
        )
