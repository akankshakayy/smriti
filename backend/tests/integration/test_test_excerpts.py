"""10.80: the release check's excerpts of real recordings follow the meetings' privacy
rules: sealed, readable by the check's token only, gone with the meeting, its retention or
the list."""

import base64
import io
import uuid
import wave
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from cryptography.exceptions import InvalidTag
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.deletion import delete_meeting
from smriti_backend.conversations.models import Conversation, TrackSource
from smriti_backend.jobs import Job, PostgresJobQueue
from smriti_backend.orgs.models import Organization
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.remote_asr.models import SCOPE_RELEASE_CHECK, SCOPE_TRANSCRIPTION
from smriti_backend.remote_asr.service import bootstrap_token
from smriti_backend.settings import Settings, get_settings
from smriti_backend.storage import LocalFileStorage
from smriti_backend.test_excerpts import service
from smriti_backend.test_excerpts.models import TestExcerpt
from smriti_worker.test_excerpt import cut

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration
KEY = base64.b64encode(b"k" * 32).decode()
Setup = tuple[Actor, uuid.UUID, Settings]
TOKEN, OTHER = "swt_release_check", "swt_transcription"


def tone(seconds: int) -> bytes:
    """Second n holds the value n + 1, so a cut shows where it came from."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16_000)
        w.writeframes(np.repeat(np.arange(1, seconds + 1) * 100, 16_000).astype("<i2").tobytes())
    return out.getvalue()


@pytest.fixture
def storage(tmp_path, monkeypatch: pytest.MonkeyPatch) -> LocalFileStorage:  # noqa: ANN001
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def setup(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> Iterator[Setup]:
    from smriti_backend.storage import get_storage

    app = client.app
    alice = make_actor("alice")
    made = client.post(
        "/conversations", json={"title": "Weekly", "meeting_type": "in_room"}, headers=alice.headers
    )
    cid = uuid.UUID(made.json()["id"])
    key = f"conversations/{cid}/audio/mic-x.wav"
    storage.save(key, tone(20))
    settings = Settings(
        **{
            **get_settings().model_dump(),
            "ops_test_excerpts": f"{cid}@5000-9000!, {cid}@0-10000, nonsense, {cid}@0-900000",
            "test_excerpt_key": KEY,
        }
    )
    with sessions.begin() as db:
        db.add(
            AudioTrack(
                conversation_id=cid, source=TrackSource.MIC, storage_key=key,
                content_type="audio/wav", size_bytes=1, sha256="0" * 64,
            )
        )  # fmt: skip
        bootstrap_token(db, TOKEN, "release-check", SCOPE_RELEASE_CHECK)
        bootstrap_token(db, OTHER, "indic", SCOPE_TRANSCRIPTION)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage] = lambda: storage
    yield alice, cid, settings
    app.dependency_overrides.pop(get_settings, None)
    app.dependency_overrides.pop(get_storage, None)


def make_all(sessions: sessionmaker[Session], storage: LocalFileStorage, settings: Settings) -> int:
    queue = PostgresJobQueue(sessions, default_max_attempts=2, retry_backoff_seconds=0)
    with sessions.begin() as db:
        queued = service.ensure(db, queue, settings)
    with sessions() as db:
        payloads = [j.payload for j in db.scalars(select(Job).where(Job.stage == service.STAGE))]
    for payload in payloads:
        cut(payload, sessions, storage, settings)
    return queued


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_excerpts_are_short_sealed_and_for_the_check_only(
    client: TestClient, setup: Setup, sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    alice, cid, settings = setup
    assert make_all(sessions, storage, settings) == 2  # the 15-minute one is refused
    assert make_all(sessions, storage, settings) == 0  # once

    with sessions() as db:
        rows = db.scalars(select(TestExcerpt).order_by(TestExcerpt.start_ms)).all()
    assert [(r.kind, r.start_ms, r.end_ms) for r in rows] == [
        ("recording", 0, 10_000),
        ("window", 5000, 9000),
    ]
    blob = storage.open(rows[1].storage_key).read()
    assert rows[1].storage_key.startswith(f"conversations/{cid}/")
    assert b"RIFF" not in blob and np.full(100, 600, "<i2").tobytes() not in blob
    with pytest.raises(InvalidTag):  # bound to its own row
        service.unseal(blob, rows[0].id, settings)

    for headers in ({}, bearer(OTHER), alice.headers):
        assert client.get("/worker/test-excerpts", headers=headers).status_code == 401
        url = f"/worker/test-excerpts/{rows[1].id}"
        assert client.get(url, headers=headers).status_code == 401
    listed = client.get("/worker/test-excerpts", headers=bearer(TOKEN)).json()
    assert sorted((x["kind"], x["seconds"]) for x in listed) == [("recording", 10), ("window", 4)]
    sound = client.get(f"/worker/test-excerpts/{rows[1].id}", headers=bearer(TOKEN))
    pcm = np.frombuffer(sound.content[44:], "<i2")
    assert len(pcm) == 4 * 16_000 and set(pcm.tolist()) == {600, 700, 800, 900}
    # The check's token opens nothing else.
    assert client.post("/worker/transcription/claim", headers=bearer(TOKEN)).status_code == 401
    with sessions() as db:
        reads = db.scalars(select(AuditLog).where(AuditLog.resource_type == "test_excerpt")).all()
    assert any(r.details.get("conversation_id") == str(cid) and r.resource_id for r in reads)


def test_deleting_the_meeting_deletes_its_excerpts(
    client: TestClient, setup: Setup, sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    alice, cid, settings = setup
    make_all(sessions, storage, settings)
    with sessions() as db:
        keys = list(db.scalars(select(TestExcerpt.storage_key)))
    assert len(keys) == 2 and all(storage.exists(k) for k in keys)
    with sessions.begin() as db:
        meeting = db.get(Conversation, cid)
        owner = db.get(User, alice.id)
        assert meeting is not None and owner is not None
        delete_meeting(db, meeting, owner)
    storage.delete_prefix(f"conversations/{cid}/")  # as the deletion does after its commit
    assert not any(storage.exists(k) for k in keys)
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(TestExcerpt)) == 0
    assert client.get("/worker/test-excerpts", headers=bearer(TOKEN)).json() == []


def test_excerpts_go_at_the_end_of_retention_or_when_unlisted(
    client: TestClient, setup: Setup, sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    _, cid, settings = setup
    make_all(sessions, storage, settings)
    with sessions.begin() as db:
        assert service.purge(db, storage, settings) == 0
    one = settings.model_copy(update={"ops_test_excerpts": f"{cid}@0-10000"})
    with sessions.begin() as db:
        assert service.purge(db, storage, one) == 1
    with sessions.begin() as db:
        key = db.scalar(select(TestExcerpt.storage_key))
        db.execute(update(Organization).values(retention_days=30))
        long_ago = datetime.now(UTC) - timedelta(days=31)
        db.execute(update(Conversation).where(Conversation.id == cid).values(created_at=long_ago))
    # Not even served before the cleanup reaches it.
    assert client.get("/worker/test-excerpts", headers=bearer(TOKEN)).json() == []
    with sessions.begin() as db:
        assert service.purge(db, storage, one) == 1
    assert key is not None and not storage.exists(key)
    assert make_all(sessions, storage, one) == 0  # and never made again
