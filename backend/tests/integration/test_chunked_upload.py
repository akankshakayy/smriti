"""Plan 12.8 (backend): resumable chunked upload with checksums while recording,
consent before the first chunk, and finalize → the normal pipeline. Synthetic
audio bytes only."""

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.audit.models import AuditLog
from smriti_backend.jobs import Job
from smriti_backend.recordings.models import AudioTrack, TrackChunk

from .conftest import Actor, MakeActor
from .test_recordings import complete, create, stored_files

pytestmark = pytest.mark.integration

PIECES = [b"\x1aE\xdf\xa3webm-header-and-first-audio", b"second-ten-seconds", b"last-piece"]


@pytest.fixture
def storage_root(client: TestClient, sessions: sessionmaker[Session], tmp_path: Path) -> Path:
    from smriti_backend.jobs import PostgresJobQueue, get_job_queue
    from smriti_backend.storage import LocalFileStorage, get_storage

    root = tmp_path / "storage"
    client.app.dependency_overrides[get_storage] = lambda: LocalFileStorage(root)  # type: ignore[attr-defined]
    client.app.dependency_overrides[get_job_queue] = lambda: PostgresJobQueue(  # type: ignore[attr-defined]
        sessions, default_max_attempts=3, retry_backoff_seconds=0
    )
    return root


@pytest.fixture
def world(
    client: TestClient, make_actor: MakeActor, storage_root: Path, sessions: sessionmaker[Session]
) -> dict:
    alice, viewer, stranger = make_actor("alice"), make_actor("victor"), make_actor("sam")
    cid = create(client, alice, "in_room")
    with sessions.begin() as db:
        db.add(ConversationAccess(conversation_id=cid, user_id=viewer.id, level=AccessLevel.VIEWER))
    return {
        "alice": alice,
        "viewer": viewer,
        "stranger": stranger,
        "cid": cid,
        "root": storage_root,
    }


def put(
    client: TestClient, actor: Actor, cid: str, index: int, data: bytes, sha: str | None = None
) -> object:
    return client.put(
        f"/conversations/{cid}/tracks/mic/chunks/{index}",
        content=data,
        headers={**actor.headers, "Content-Type": "audio/webm;codecs=opus",
                 "X-Chunk-SHA256": sha or hashlib.sha256(data).hexdigest()},
    )  # fmt: skip


def consent(client: TestClient, actor: Actor, cid: str, informed: bool = True) -> object:
    return client.post(
        f"/conversations/{cid}/recording/consent",
        json={"participants_informed": informed, "notice_version": "web-recorder-1"},
        headers=actor.headers,
    )


def test_no_chunk_is_accepted_before_consent(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice, cid = world["alice"], world["cid"]
    assert put(client, alice, cid, 0, PIECES[0]).status_code == 428  # type: ignore[attr-defined]
    assert consent(client, alice, cid, informed=False).status_code == 422  # type: ignore[attr-defined]
    assert consent(client, world["viewer"], cid).status_code == 403  # type: ignore[attr-defined]
    ok = consent(client, alice, cid)
    assert ok.status_code == 200 and ok.json()["recording_notice_version"] == "web-recorder-1"  # type: ignore[attr-defined]
    conversation = client.get(f"/conversations/{cid}", headers=alice.headers).json()
    assert conversation["recording_consent_at"] is not None
    assert put(client, alice, cid, 0, PIECES[0]).status_code == 200  # type: ignore[attr-defined]
    with sessions() as db:
        entry = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "recording_consent")
        ).one()
        assert entry.actor_user_id == alice.id and entry.details["participants_informed"] is True


def test_chunks_are_checked_deduplicated_and_resumable(client: TestClient, world: dict) -> None:
    alice, cid = world["alice"], world["cid"]
    consent(client, alice, cid)
    assert put(client, alice, cid, 0, PIECES[0], sha="0" * 64).status_code == 422  # type: ignore[attr-defined]
    first = put(client, alice, cid, 0, PIECES[0])
    assert first.json()["status"] == "stored"  # type: ignore[attr-defined]
    assert put(client, alice, cid, 1, PIECES[1]).json()["status"] == "stored"  # type: ignore[attr-defined]
    # The tab crashed here. Re-sending what the server has is harmless...
    assert put(client, alice, cid, 1, PIECES[1]).json()["status"] == "already_received"  # type: ignore[attr-defined]
    # ...but a different body for a received index is refused.
    assert put(client, alice, cid, 1, b"other bytes").status_code == 409  # type: ignore[attr-defined]
    # Resume: the server says where to carry on.
    listed = client.get(f"/conversations/{cid}/tracks/mic/chunks", headers=alice.headers).json()
    assert listed["next_index"] == 2 and listed["finalized"] is False
    assert [c["index"] for c in listed["chunks"]] == [0, 1]
    assert listed["total_bytes"] == len(PIECES[0]) + len(PIECES[1])
    assert put(client, alice, cid, 2, PIECES[2]).status_code == 200  # type: ignore[attr-defined]
    # Others: a viewer may look but not upload; a stranger learns nothing.
    assert put(client, world["viewer"], cid, 3, b"x").status_code == 403  # type: ignore[attr-defined]
    assert put(client, world["stranger"], cid, 3, b"x").status_code == 404  # type: ignore[attr-defined]


def test_finalize_joins_the_chunks_and_complete_starts_the_pipeline(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice, cid = world["alice"], world["cid"]
    consent(client, alice, cid)
    for i, piece in enumerate(PIECES[:2]):
        put(client, alice, cid, i, piece)
    url = f"/conversations/{cid}/tracks/mic/chunks/finalize"
    missing = client.post(url, json={"chunk_count": 3}, headers=alice.headers)
    assert missing.status_code == 409 and "missing [2]" in missing.json()["detail"]
    put(client, alice, cid, 2, PIECES[2])
    done = client.post(
        url, json={"chunk_count": 3, "content_type": "audio/webm"}, headers=alice.headers
    )
    assert done.status_code == 201, done.text
    joined = b"".join(PIECES)
    track = done.json()
    assert track["sha256"] == hashlib.sha256(joined).hexdigest() and track["size_bytes"] == len(
        joined
    )
    with sessions() as db:
        row = db.scalars(select(AudioTrack)).one()
        assert row.content_type == "audio/webm" and row.storage_key.endswith(".webm")
        assert db.scalars(select(TrackChunk)).all() == []
    files = stored_files(world["root"])
    assert [f.read_bytes() for f in files] == [joined]  # chunk files are gone
    assert client.post(url, json={"chunk_count": 3}, headers=alice.headers).status_code == 409
    assert put(client, alice, cid, 3, b"late").status_code == 409  # type: ignore[attr-defined]

    started = complete(client, alice, cid)
    assert started.status_code == 200, started.text
    with sessions() as db:
        assert [j.stage for j in db.scalars(select(Job))] == ["transcribe"]
        entry = db.scalars(select(AuditLog).where(AuditLog.resource_type == "audio_track")).one()
        assert entry.details["via"] == "chunked upload" and entry.details["chunks"] == 3


def test_in_person_meetings_have_no_system_track(client: TestClient, world: dict) -> None:
    alice, cid = world["alice"], world["cid"]
    consent(client, alice, cid)
    response = client.put(
        f"/conversations/{cid}/tracks/system/chunks/0", content=b"x",
        headers={**alice.headers, "X-Chunk-SHA256": hashlib.sha256(b"x").hexdigest()},
    )  # fmt: skip
    assert response.status_code == 422


def test_a_slow_upload_does_not_stop_the_server(client: TestClient, world: dict) -> None:
    """Two uploads of one meeting at once, the first arriving slowly: the second is served
    meanwhile (the row lock was once held while waiting for the body: a deadlock)."""
    import asyncio
    import threading
    from collections.abc import AsyncIterator

    import httpx

    alice, cid = world["alice"], world["cid"]
    consent(client, alice, cid)
    slow, fast = b"first-half" + b"second-half", b"another-chunk"
    seen: dict[str, int] = {}

    def url(index: int) -> str:
        return f"/conversations/{cid}/tracks/mic/chunks/{index}"

    def headers(data: bytes) -> dict[str, str]:
        return {**alice.headers, "Content-Type": "audio/webm;codecs=opus",
                "X-Chunk-SHA256": hashlib.sha256(data).hexdigest()}  # fmt: skip

    async def go() -> None:
        started, release = asyncio.Event(), asyncio.Event()

        async def body() -> AsyncIterator[bytes]:
            yield slow[:10]
            started.set()
            await release.wait()
            yield slow[10:]

        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
            first = asyncio.create_task(web.put(url(0), content=body(), headers=headers(slow)))
            await started.wait()
            await asyncio.sleep(0.3)
            seen["second"] = (
                await web.put(url(1), content=fast, headers=headers(fast))
            ).status_code
            release.set()
            seen["first"] = (await first).status_code

    thread = threading.Thread(target=lambda: asyncio.run(go()), daemon=True)
    thread.start()
    thread.join(20)
    assert not thread.is_alive(), "the server stopped answering"
    assert seen == {"first": 200, "second": 200}
