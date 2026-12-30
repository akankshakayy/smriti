"""Originals are compared with their upload checksums, and copies with originals."""

import hashlib
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import TrackSource
from smriti_backend.ops.recordings_check import run
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.storage import LocalFileStorage

from .conftest import MakeActor

pytestmark = pytest.mark.integration


def test_intact_changed_missing_and_copies(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    alice = make_actor("alice")
    storage = LocalFileStorage(tmp_path / "storage")
    sound = bytes(range(256)) * 9000  # more than two pieces
    ids = []
    for name in ("whole", "changed", "gone"):
        made = client.post(
            "/conversations", json={"title": name, "meeting_type": "in_room"}, headers=alice.headers
        )
        ids.append(made.json()["id"])
        key, data = f"conversations/{ids[-1]}/audio/mic-x.wav", sound + name.encode()
        if name != "gone":
            storage.save(key, data if name == "whole" else data[:-1])
        with sessions.begin() as db:
            db.add(
                AudioTrack(
                    conversation_id=uuid.UUID(ids[-1]),
                    source=TrackSource.MIC,
                    storage_key=key,
                    content_type="audio/wav",
                    size_bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                )
            )
    whole = sound + b"whole"
    full = f"{len(whole)}:{hashlib.sha256(whole).hexdigest()[:16]}"
    begin = f"1500000:{hashlib.sha256(whole[:1_500_000]).hexdigest()}"
    with sessions() as db:
        alone = run(db, storage, "true")
        found = run(db, storage, f"{full}, 5:{'0' * 16}")
        part = run(db, storage, begin)
    assert (alone["checked"], alone["intact"], alone["copies"]) == (3, 1, {})
    assert set(alone["changed"]) == set(ids[1:])
    assert found["copies"] == {full: {"meeting": ids[0], "original_intact": True, "whole": True}}
    assert part["copies"][begin]["whole"] is False
