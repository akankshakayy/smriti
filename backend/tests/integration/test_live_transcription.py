"""Live transcription, app side (plan 10.23): a chunk of a browser recording (the
first, or the first after live transcription became possible) starts a live job for the
Indic worker, which reads the chunks while the meeting runs; after `complete` it gets
the finished track and its result is ingested as usual. Synthetic audio bytes only."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.jobs import Job, JobStatus
from smriti_backend.remote_asr.live import active_live_job
from smriti_backend.remote_asr.models import ServiceToken
from smriti_backend.remote_asr.service import bootstrap_token, hand_over_stale
from smriti_backend.settings import get_settings

from .test_chunked_upload import PIECES, consent, put, storage_root, world  # noqa: F401
from .test_recordings import complete

pytestmark = pytest.mark.integration
TOKEN = "swt_live_" + "l" * 40
WORKER = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def live_on(
    monkeypatch: pytest.MonkeyPatch,
    sessions: sessionmaker[Session],
    storage_root: object,  # noqa: F811
) -> None:
    from smriti_backend.remote_asr import api as remote_api
    from smriti_backend.storage import LocalFileStorage

    # The worker API reads chunks from the same (temporary) storage as the uploads.
    monkeypatch.setattr(remote_api, "get_storage", lambda: LocalFileStorage(storage_root))
    monkeypatch.setenv("LIVE_TRANSCRIPTION", "true")
    monkeypatch.setenv("ASR_PROVIDERS", "indic_worker,faster_whisper")
    get_settings.cache_clear()
    with sessions.begin() as db:
        bootstrap_token(db, TOKEN)
        db.execute(update(ServiceToken).values(last_seen_at=datetime.now(UTC)))


def live_jobs(sessions: sessionmaker[Session]) -> list[Job]:
    with sessions() as db:
        return [
            j
            for j in db.scalars(select(Job).where(Job.stage == "transcribe_indic"))
            if j.payload.get("live")
        ]


def test_a_recording_is_transcribed_live_and_left_to_it_at_the_end(
    client: TestClient,
    world: dict,  # noqa: F811
    sessions: sessionmaker[Session],
) -> None:
    alice, cid = world["alice"], world["cid"]
    consent(client, alice, cid)
    assert put(client, alice, cid, 0, PIECES[0]).status_code == 200
    assert put(client, alice, cid, 1, PIECES[1]).status_code == 200
    (job,) = live_jobs(sessions)
    assert job.payload["parts"] == [0] and job.payload["fallbacks"] == ["faster_whisper"]

    claim = client.post("/worker/transcription/claim", headers=WORKER).json()
    assert (claim["live"], claim["tracks"]) == (True, [])
    lease = {**WORKER, "X-Lease-Token": claim["lease_token"]}
    state = client.get(f"/worker/transcription/jobs/{claim['job_id']}/live", headers=lease).json()
    assert state["complete"] is False and state["sources"]["mic"]["chunks"] == 2
    got = client.get(
        f"/worker/transcription/jobs/{claim['job_id']}/live/mic/chunks",
        params={"start": 0, "end": 2},
        headers=lease,
    )
    assert got.content == PIECES[0] + PIECES[1]
    assert (
        client.get(
            f"/worker/transcription/jobs/{claim['job_id']}/live/mic/chunks",
            params={"start": 1, "end": 3},
            headers=lease,
        ).status_code
        == 404
    )  # chunk 2 is not there yet
    assert (
        client.get(f"/worker/transcription/jobs/{claim['job_id']}/live", headers=WORKER).status_code
        == 422
    )  # no lease, no audio

    put(client, alice, cid, 2, PIECES[2])
    fin = client.post(
        f"/conversations/{cid}/tracks/mic/chunks/finalize",
        json={"chunk_count": 3},
        headers=alice.headers,
    )
    assert fin.status_code == 201, fin.text
    # Attendees added during the meeting (10.70): the claim, at the first chunk, had no
    # hint; the state the worker reads at the end has it.
    assert claim["num_speakers_hint"] is None and state["num_speakers_hint"] is None
    for name in ("Guest one", "Guest two"):
        added = client.post(
            f"/conversations/{cid}/attendees", json=[{"display_name": name}], headers=alice.headers
        )
        assert added.status_code in (200, 201), added.text
    assert complete(client, alice, cid).status_code == 200
    state = client.get(f"/worker/transcription/jobs/{claim['job_id']}/live", headers=lease).json()
    assert state["num_speakers_hint"] >= 2
    assert state["complete"] is True and [t["source"] for t in state["tracks"]] == ["mic"]
    with sessions() as db:
        assert active_live_job(db, uuid.UUID(cid), 0) is not None  # `transcribe` leaves it


def test_no_live_job_without_a_worker_or_when_switched_off(
    client: TestClient,
    world: dict,  # noqa: F811
    sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, cid = world["alice"], world["cid"]
    consent(client, alice, cid)
    with sessions.begin() as db:
        db.execute(update(ServiceToken).values(last_seen_at=datetime.now(UTC) - timedelta(hours=1)))
    put(client, alice, cid, 0, PIECES[0])
    assert live_jobs(sessions) == []
    monkeypatch.setenv("LIVE_TRANSCRIPTION", "false")
    get_settings.cache_clear()
    with sessions.begin() as db:
        db.execute(update(ServiceToken).values(last_seen_at=datetime.now(UTC)))
    put(client, alice, cid, 1, PIECES[1])
    assert live_jobs(sessions) == []
    # Switched on (or the worker back) in the middle of the meeting: the next chunk
    # starts it, and the worker reads from chunk 0.
    monkeypatch.setenv("LIVE_TRANSCRIPTION", "true")
    get_settings.cache_clear()
    put(client, alice, cid, 2, PIECES[2])
    (job,) = live_jobs(sessions)
    assert job.payload["parts"] == [0]


def test_a_waiting_live_job_of_an_open_recording_is_dropped_without_fallback(
    client: TestClient,
    world: dict,  # noqa: F811
    sessions: sessionmaker[Session],
) -> None:
    alice, cid = world["alice"], world["cid"]
    consent(client, alice, cid)
    put(client, alice, cid, 0, PIECES[0])
    with sessions.begin() as db:
        db.execute(update(Job).values(created_at=datetime.now(UTC) - timedelta(hours=1)))
        db.execute(update(ServiceToken).values(last_seen_at=datetime.now(UTC) - timedelta(hours=1)))
    from smriti_backend.jobs import PostgresJobQueue

    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    with sessions.begin() as db:
        assert hand_over_stale(db, queue, get_settings()) == 0
    (job,) = live_jobs(sessions)
    assert job.status == JobStatus.CANCELLED
    with sessions() as db:
        assert db.scalars(select(Job).where(Job.stage == "transcribe")).all() == []
    # A lost live job is replaced on the next chunk, at most MAX_LIVE_JOBS per part.
    with sessions.begin() as db:
        db.execute(update(ServiceToken).values(last_seen_at=datetime.now(UTC)))
    put(client, alice, cid, 1, PIECES[1])
    assert len(live_jobs(sessions)) == 2
    put(client, alice, cid, 2, PIECES[2])
    assert len(live_jobs(sessions)) == 2  # one is waiting: no third
    with sessions.begin() as db:
        db.execute(
            update(Job).where(Job.stage == "transcribe_indic").values(status=JobStatus.CANCELLED)
        )
    from smriti_backend.remote_asr.live import MAX_LIVE_JOBS

    for n in range(3, 3 + MAX_LIVE_JOBS):
        put(client, alice, cid, n, PIECES[n % len(PIECES)])
        with sessions.begin() as db:
            db.execute(
                update(Job)
                .where(Job.stage == "transcribe_indic")
                .values(status=JobStatus.CANCELLED)
            )
    assert len(live_jobs(sessions)) == MAX_LIVE_JOBS
