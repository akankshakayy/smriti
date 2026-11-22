"""Uploading audio tracks, completing a recording, and who may do either."""

import hashlib
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue, get_job_queue
from smriti_backend.settings import get_settings
from smriti_backend.storage import LocalFileStorage, get_storage

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration

MIC_AUDIO = b"RIFF....WAVEfmt mic-audio-bytes"
SYSTEM_AUDIO = b"RIFF....WAVEfmt system-audio-bytes"


@pytest.fixture
def storage_root(client: TestClient, sessions: sessionmaker[Session], tmp_path: Path) -> Path:
    root = tmp_path / "storage"
    app = client.app
    app.dependency_overrides[get_storage] = lambda: LocalFileStorage(root)  # type: ignore[attr-defined]
    app.dependency_overrides[get_job_queue] = lambda: PostgresJobQueue(  # type: ignore[attr-defined]
        sessions, default_max_attempts=3, retry_backoff_seconds=0
    )
    return root


@pytest.fixture
def alice(make_actor: MakeActor, storage_root: Path) -> Actor:
    return make_actor("alice")


def create(client: TestClient, actor: Actor, meeting_type: str = "online") -> str:
    response = client.post(
        "/conversations",
        json={"title": "Standup", "meeting_type": meeting_type},
        headers=actor.headers,
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload(
    client: TestClient,
    actor: Actor,
    conversation_id: str,
    source: str,
    data: bytes = MIC_AUDIO,
    content_type: str = "audio/wav",
) -> httpx.Response:
    return client.post(
        f"/conversations/{conversation_id}/tracks/{source}",
        files={"file": (f"{source}.wav", data, content_type)},
        headers=actor.headers,
    )


def complete(client: TestClient, actor: Actor, conversation_id: str) -> httpx.Response:
    return client.post(
        f"/conversations/{conversation_id}/recording/complete", headers=actor.headers
    )


def stored_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def jobs(sessions: sessionmaker[Session]) -> list[Job]:
    with sessions() as session:
        return list(session.scalars(select(Job)))


def test_online_meeting_upload_and_complete(
    client: TestClient, sessions: sessionmaker[Session], alice: Actor, storage_root: Path
) -> None:
    conversation_id = create(client, alice)

    mic = upload(client, alice, conversation_id, "mic", MIC_AUDIO)
    system = upload(client, alice, conversation_id, "system", SYSTEM_AUDIO)

    assert mic.status_code == 201, mic.text
    assert system.status_code == 201, system.text
    assert mic.json()["sha256"] == hashlib.sha256(MIC_AUDIO).hexdigest()
    assert mic.json()["size_bytes"] == len(MIC_AUDIO)
    assert mic.json()["original_filename"] == "mic.wav"
    assert sorted(p.read_bytes() for p in stored_files(storage_root)) == sorted(
        [MIC_AUDIO, SYSTEM_AUDIO]
    )

    listed = client.get(f"/conversations/{conversation_id}/tracks", headers=alice.headers)
    assert [t["source"] for t in listed.json()] == ["mic", "system"]

    downloaded = client.get(
        f"/conversations/{conversation_id}/tracks/system/audio", headers=alice.headers
    )
    assert downloaded.status_code == 200
    assert downloaded.content == SYSTEM_AUDIO
    assert downloaded.headers["content-type"] == "audio/wav"

    completed = complete(client, alice, conversation_id)
    assert completed.status_code == 200, completed.text
    [job] = jobs(sessions)
    assert str(job.id) == completed.json()["job_id"]
    assert job.stage == "transcribe"
    assert job.payload == {"conversation_id": conversation_id}
    assert job.status == JobStatus.PENDING

    conversation = client.get(f"/conversations/{conversation_id}", headers=alice.headers).json()
    assert conversation["meeting_type"] == "online"
    assert conversation["recording_completed_at"] is not None

    with sessions() as session:
        actions = {
            (entry.action, entry.resource_type)
            for entry in session.scalars(select(AuditLog).where(AuditLog.actor_user_id == alice.id))
        }
    assert {
        (AuditAction.CREATE, "audio_track"),
        (AuditAction.READ, "audio_track"),
        (AuditAction.EDIT, "conversation"),
    } <= actions


def test_in_room_meeting_has_only_a_mic_track(
    client: TestClient, sessions: sessionmaker[Session], alice: Actor
) -> None:
    conversation_id = create(client, alice, "in_room")

    assert upload(client, alice, conversation_id, "system").status_code == 422
    assert upload(client, alice, conversation_id, "mic").status_code == 201
    assert complete(client, alice, conversation_id).status_code == 200
    assert len(jobs(sessions)) == 1


def test_complete_requires_every_track(
    client: TestClient, sessions: sessionmaker[Session], alice: Actor
) -> None:
    conversation_id = create(client, alice)
    upload(client, alice, conversation_id, "mic")

    response = complete(client, alice, conversation_id)

    assert response.status_code == 422
    assert "system" in response.json()["detail"]
    assert jobs(sessions) == []


def test_tracks_are_never_replaced(client: TestClient, alice: Actor, storage_root: Path) -> None:
    conversation_id = create(client, alice)
    assert upload(client, alice, conversation_id, "mic", MIC_AUDIO).status_code == 201

    again = upload(client, alice, conversation_id, "mic", b"different bytes")

    assert again.status_code == 409
    assert [p.read_bytes() for p in stored_files(storage_root)] == [MIC_AUDIO]


def test_completed_recording_is_closed(
    client: TestClient, sessions: sessionmaker[Session], alice: Actor
) -> None:
    conversation_id = create(client, alice, "in_room")
    upload(client, alice, conversation_id, "mic")
    assert complete(client, alice, conversation_id).status_code == 200

    assert complete(client, alice, conversation_id).status_code == 409
    assert len(jobs(sessions)) == 1


@pytest.mark.parametrize(
    ("data", "content_type", "expected"),
    [
        (MIC_AUDIO, "text/plain", 415),
        (MIC_AUDIO, "application/octet-stream", 415),
        (b"", "audio/wav", 422),
    ],
)
def test_rejected_uploads_leave_nothing_behind(
    client: TestClient,
    alice: Actor,
    storage_root: Path,
    data: bytes,
    content_type: str,
    expected: int,
) -> None:
    conversation_id = create(client, alice)

    response = upload(client, alice, conversation_id, "mic", data, content_type)

    assert response.status_code == expected, response.text
    assert stored_files(storage_root) == []
    tracks = client.get(f"/conversations/{conversation_id}/tracks", headers=alice.headers)
    assert tracks.json() == []


def test_upload_size_limit(
    client: TestClient, alice: Actor, storage_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation_id = create(client, alice)
    monkeypatch.setattr(get_settings(), "max_upload_bytes", len(MIC_AUDIO) - 1)

    response = upload(client, alice, conversation_id, "mic", MIC_AUDIO)

    assert response.status_code == 413
    assert stored_files(storage_root) == []


def test_access_to_tracks(
    client: TestClient, make_actor: MakeActor, alice: Actor, storage_root: Path
) -> None:
    viewer = make_actor("victor")
    editor = make_actor("edith")
    stranger = make_actor("sam")
    admin = make_actor("ada", Role.ADMIN)
    conversation_id = create(client, alice)
    for user, level in ((viewer, "viewer"), (editor, "editor")):
        shared = client.post(
            f"/conversations/{conversation_id}/shares",
            json={"user_id": str(user.id), "level": level},
            headers=alice.headers,
        )
        assert shared.status_code == 200

    # Uploading and completing need editor access; strangers learn nothing.
    assert upload(client, stranger, conversation_id, "mic").status_code == 404
    assert upload(client, viewer, conversation_id, "mic").status_code == 403
    assert upload(client, editor, conversation_id, "mic").status_code == 201
    assert upload(client, admin, conversation_id, "system").status_code == 404  # no content rights
    assert upload(client, editor, conversation_id, "system").status_code == 201
    assert complete(client, viewer, conversation_id).status_code == 403
    assert complete(client, stranger, conversation_id).status_code == 404

    # Listing and downloading need viewer access.
    for actor, expected in ((stranger, 404), (viewer, 200), (admin, 404)):
        listed = client.get(f"/conversations/{conversation_id}/tracks", headers=actor.headers)
        audio = client.get(
            f"/conversations/{conversation_id}/tracks/mic/audio", headers=actor.headers
        )
        assert (listed.status_code, audio.status_code) == (expected, expected)


def test_download_missing_track_is_404(client: TestClient, alice: Actor) -> None:
    conversation_id = create(client, alice)
    response = client.get(
        f"/conversations/{conversation_id}/tracks/mic/audio", headers=alice.headers
    )
    assert response.status_code == 404


def test_unknown_conversation_is_404(client: TestClient, alice: Actor) -> None:
    assert upload(client, alice, str(uuid.uuid4()), "mic").status_code == 404
