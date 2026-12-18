# ruff: noqa: F811 - the fixtures imported from test_voice_diag are parameters here
"""Voice evals with their models on the R730 host (plan 10.60): only the voice runner's
token claims the work and sees times only; the embeddings it posts are temporary
working data, sealed with their own key and deleted after scoring, on failure, on
cancel, after 24 hours, at start-up and with a meeting; nothing readable in the
database or the logs. Synthetic tones and random vectors only."""

import base64
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from cryptography.exceptions import InvalidTag
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations import deletion
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import Job, JobStatus, get_job_queue
from smriti_backend.remote_asr.models import SCOPE_VOICE
from smriti_backend.remote_asr.service import bootstrap_token
from smriti_backend.settings import Settings, get_settings
from smriti_backend.voice_host import api as voice_api
from smriti_backend.voice_host import service
from smriti_worker import voice_diag

from .test_voice_diag import EMBED_KEY, KEY, env, world  # noqa: F401 - fixtures

pytestmark = pytest.mark.integration

TOKEN = "swt_voice_" + "v" * 40
INDIC = "swt_indic_" + "i" * 40


@pytest.fixture
def voice(
    client: TestClient,
    sessions: sessionmaker[Session],
    world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, str]:
    # The API's queue is the test database's (never the dev database's).
    client.app.dependency_overrides[get_job_queue] = lambda: world["queue"]  # type: ignore[attr-defined]
    with sessions.begin() as db:
        assert bootstrap_token(db, TOKEN, "voice-host", SCOPE_VOICE) == "created"
        bootstrap_token(db, INDIC)
    monkeypatch.setattr(voice_api, "get_storage", lambda: world["store"])
    monkeypatch.setattr(deletion, "get_storage", lambda: world["store"])
    return {"Authorization": f"Bearer {TOKEN}"}


def plan(sessions: sessionmaker[Session], world: dict[str, Any]) -> uuid.UUID:
    out = voice_diag.plan(
        sessions, world["store"], get_settings(), "2/12/26", models=(), queue=world["queue"]
    )
    return uuid.UUID(out["job_id"])


def claim(client: TestClient, voice: dict[str, str]) -> dict[str, Any]:
    r = client.post("/worker/voice/claim", headers=voice)
    assert r.status_code == 200, r.text
    return dict(r.json())


VECTORS = np.random.default_rng(1).normal(size=(2, 4)).astype("<f4")


def part(client: TestClient, voice: dict[str, str], job: dict[str, Any], **extra: Any) -> Any:  # noqa: ANN401
    body = {
        "lease_token": job["lease_token"],
        "model": "m",
        "keys": ["t0", "t1"],
        "dim": 4,
        "vectors": base64.b64encode(VECTORS.tobytes()).decode(),
        "features": {"t0": {"ok": 1}},
        "metrics": {"peak_mb": 512.5, "load_seconds": 1.0},
        **extra,
    }
    return client.post(f"/worker/voice/jobs/{job['job_id']}/part", json=body, headers=voice)


def folder_files(world: dict[str, Any], job_id: object) -> list[bytes]:
    root = world["store"]._path(service.folder(uuid.UUID(str(job_id))).rstrip("/"))  # type: ignore[attr-defined]
    return [p.read_bytes() for p in root.rglob("*") if p.is_file()] if root.is_dir() else []


def test_only_the_voice_token_claims_and_the_host_sees_times_only(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any],
    voice: dict[str, str],
) -> None:  # fmt: skip
    plan(sessions, world)
    for headers in ({"Authorization": f"Bearer {INDIC}"}, {}):
        assert client.post("/worker/voice/claim", headers=headers).status_code == 401
    job = claim(client, voice)
    text = repr(job)
    # Track ids, times and model names only: no meeting, person or storage key.
    for secret in (str(world["cid"]), str(world["asha"].id), str(world["ravi"].id),
                   "conversations/", "u:", "2/12/26"):  # fmt: skip
        assert secret not in text
    assert {"tracks", "work", "lease_token", "expires_at"} <= set(job)
    assert "private" not in job["work"]
    track = job["tracks"][0]["track_id"]
    lease = {"X-Lease-Token": job["lease_token"], **voice}
    r = client.get(f"/worker/voice/jobs/{job['job_id']}/tracks/{track}", headers=lease)
    assert r.status_code == 200 and len(r.content) > 1000
    r = client.get(f"/worker/voice/jobs/{job['job_id']}/tracks/{uuid.uuid4()}", headers=lease)
    assert r.status_code == 404
    wrong = {"X-Lease-Token": str(uuid.uuid4()), **voice}
    r = client.get(f"/worker/voice/jobs/{job['job_id']}/tracks/{track}", headers=wrong)
    assert r.status_code == 409
    # The app's own worker never runs the host's stage.
    with sessions() as db:
        assert db.get(Job, uuid.UUID(job["job_id"])).status == JobStatus.RUNNING


def test_parts_are_sealed_numbers_only_then_read_once_and_deleted(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any],
    voice: dict[str, str], caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG)
    plan(sessions, world)
    job = claim(client, voice)
    assert part(client, voice, job, metrics={"note": "some words"}).status_code == 422
    assert part(client, voice, job, dim=5).status_code == 422
    assert part(client, voice, job).status_code == 202
    files = folder_files(world, job["job_id"])
    assert len(files) == 1
    raw = VECTORS.tobytes()
    blob = files[0]
    # Sealed: neither the vectors nor the JSON around them can be read.
    assert raw not in blob and b"t0" not in blob and b"peak_mb" not in blob
    assert base64.b64encode(raw) not in blob
    jid = uuid.UUID(job["job_id"])
    with sessions() as db:
        stored = db.get(Job, jid).payload["parts"][0]
    with pytest.raises(InvalidTag):
        service.unseal(blob, uuid.uuid4(), stored, get_settings())  # bound to its job
    other = Settings(voice_embed_key=base64.b64encode(bytes(32)).decode())
    with pytest.raises(InvalidTag):
        service.unseal(blob, jid, stored, other)  # and to its key
    # Nothing readable in the database or the logs: counts and sizes only.
    with sessions() as db:
        payload = repr(db.get(Job, jid).payload)
        audits = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "voice_embeddings")
        ).all()
    assert base64.b64encode(raw).decode() not in payload
    assert audits and audits[0].details["vectors"] == 2
    for a in audits:  # counts, sizes and names only
        assert all(isinstance(v, int) or len(str(v)) <= 40 for v in a.details.values())
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert base64.b64encode(raw).decode() not in logged
    # Done: the scoring stage is queued; it reads the parts once and deletes them.
    r = client.post(f"/worker/voice/jobs/{job['job_id']}/done",
                    json={"lease_token": job["lease_token"], "metrics": {"seconds": 3}},
                    headers=voice)  # fmt: skip
    assert r.status_code == 202, r.text
    with sessions.begin() as db:
        got, blobs = service.read_parts(db, world["store"], get_settings(), jid)
        assert got.payload["score_job_id"]
    assert len(blobs) == 1 and b'"t0"' in blobs[0]
    assert folder_files(world, jid) == []
    with sessions.begin() as db, pytest.raises(FileNotFoundError):
        service.read_parts(db, world["store"], get_settings(), jid)


def test_a_failed_job_leaves_nothing(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any],
    voice: dict[str, str],
) -> None:  # fmt: skip
    plan(sessions, world)
    job = claim(client, voice)
    assert part(client, voice, job).status_code == 202
    r = client.post(f"/worker/voice/jobs/{job['job_id']}/fail",
                    json={"lease_token": job["lease_token"], "error": "MemoryError: x"},
                    headers=voice)  # fmt: skip
    assert r.status_code == 200
    assert folder_files(world, job["job_id"]) == []
    with sessions() as db:
        j = db.get(Job, uuid.UUID(job["job_id"]))
        assert j.status == JobStatus.FAILED and j.last_error == "voice host: MemoryError"
    assert part(client, voice, job).status_code == 409


def test_cancelled_expired_and_start_up_leave_nothing(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any],
    voice: dict[str, str],
) -> None:  # fmt: skip
    store, settings = world["store"], get_settings()
    # Cancelled.
    plan(sessions, world)
    job = claim(client, voice)
    assert part(client, voice, job).status_code == 202
    jid = uuid.UUID(job["job_id"])
    with sessions.begin() as db:
        db.get(Job, jid).transition(JobStatus.CANCELLED)
    with sessions.begin() as db:
        assert service.purge_stale(db, store, settings) == 1
    assert folder_files(world, jid) == []
    # Expired: 24 hours after it was queued, whatever happens; the host hears it.
    plan(sessions, world)
    job = claim(client, voice)
    assert part(client, voice, job).status_code == 202
    jid = uuid.UUID(job["job_id"])
    with sessions.begin() as db:
        old = datetime.now(UTC) - timedelta(hours=24, minutes=1)
        db.execute(update(Job).where(Job.id == jid).values(created_at=old))
    r = client.post(f"/worker/voice/jobs/{jid}/heartbeat",
                    json={"lease_token": job["lease_token"]}, headers=voice)  # fmt: skip
    assert r.json() == {"continue": False}
    assert part(client, voice, job).status_code == 410
    with sessions.begin() as db:
        assert service.purge_stale(db, store, settings) == 1
    assert folder_files(world, jid) == []
    with sessions() as db:
        assert db.get(Job, jid).status == JobStatus.FAILED
    # Start-up: unfinished voice jobs stop and every folder goes.
    plan(sessions, world)
    job = claim(client, voice)
    assert part(client, voice, job).status_code == 202
    jid = uuid.UUID(job["job_id"])
    with sessions.begin() as db:
        assert service.on_startup(db, store) == 1
    assert folder_files(world, jid) == []
    with sessions() as db:
        assert db.get(Job, jid).status == JobStatus.FAILED
    assert part(client, voice, job).status_code == 409


def test_deleting_a_meeting_deletes_the_embeddings_of_its_speech(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any],
    voice: dict[str, str],
) -> None:  # fmt: skip
    plan(sessions, world)
    job = claim(client, voice)
    assert part(client, voice, job).status_code == 202
    jid = uuid.UUID(job["job_id"])
    assert folder_files(world, jid)
    with sessions.begin() as db:
        c = db.get(Conversation, world["cid"])
        owner = db.get(User, c.owner_id)
        result = deletion.delete_meeting(db, c, owner)
        assert result.counts["voice_jobs"] == 1
    assert folder_files(world, jid) == []
    with sessions() as db:
        assert db.get(Job, jid) is None  # stopped, then removed with the meeting's jobs
    assert part(client, voice, job).status_code == 404


def test_the_embedding_key_is_its_own() -> None:
    assert service.enabled(Settings(voice_embed_key=EMBED_KEY, voiceprint_key=KEY))
    assert not service.enabled(Settings(voice_embed_key=KEY, voiceprint_key=KEY))
    assert not service.enabled(Settings(voice_embed_key="", voiceprint_key=KEY))
    assert not service.enabled(Settings(voice_embed_key="c2hvcnQ=", voiceprint_key=KEY))


REAL_MODEL = Path(__file__).resolve().parents[3] / "data/models/diarization"
REAL_MODEL = REAL_MODEL / "wespeaker_en_voxceleb_resnet34_LM.onnx"


@pytest.mark.skipif(
    not (REAL_MODEL.is_file() or (Path.cwd() / "data/models/diarization").is_dir()),
    reason="needs the diarization embedding model (make diarization-models)",
)
def test_the_real_runner_over_http_with_a_model_in_its_own_process(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any],
    voice: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:  # fmt: skip
    """What runs on the R730: the runner claims over HTTP, decodes the tracks once,
    loads the production model in a spawned process (its peak memory reported), posts
    the parts, and the app's scoring stage reads and deletes them."""
    from smriti_worker import voice_clips
    from smriti_worker import voice_host as runner

    model = REAL_MODEL
    if not model.is_file():
        model = Path.cwd() / "data/models/diarization/wespeaker_en_voxceleb_resnet34_LM.onnx"
    if not model.is_file():
        pytest.skip("no diarization embedding model here")
    cohort = tmp_path / "voice-eval" / "cohort" / f"librispeech-{model.stem}.npy"
    cohort.parent.mkdir(parents=True)
    np.save(cohort, np.random.default_rng(3).normal(size=(8, 256)).astype(np.float32))
    monkeypatch.setenv("DIARIZATION_EMBEDDING_MODEL", str(model))
    monkeypatch.setenv("VOICE_EVAL_DIR", str(tmp_path / "voice-eval"))
    get_settings.cache_clear()
    # The app plans with the real model's name; the fake prints use another model, so
    # the scores are not the point here: memory, transport and deletion are.
    jid = plan(sessions, world)
    http = runner.Client("http://testserver", TOKEN, api="/worker/voice")
    client.headers["Authorization"] = f"Bearer {TOKEN}"
    http._http = client  # the app in this process stands in for the server
    progress = runner.Progress(str(tmp_path / "progress.log"))
    job = http.claim()
    assert job is not None and job["job_id"] == str(jid)
    runner.run_job(http, job, get_settings(), progress, threads=2, limit=600)
    with sessions() as db:
        embed = db.get(Job, jid)
        assert embed.status == JobStatus.SUCCEEDED, embed.last_error
        host = embed.payload["host_metrics"]
        score_id = embed.payload["score_job_id"]
    row = host["models"][model.stem]
    assert row.get("failed") is None and row["peak_mb"] > 50 and row["load_seconds"] >= 0
    assert folder_files(world, jid)  # sealed parts wait for the scoring stage
    # (The world's voiceprints are fake tones, so only the hand-off is checked here.)
    with sessions.begin() as db:
        _job, blobs = service.read_parts(db, world["store"], get_settings(), jid)
    parts = voice_clips.Parts(blobs)
    assert parts.models() == [model.stem]
    vectors = parts.vectors[(model.stem, "none")]
    assert vectors and all(v.shape == (256,) for v in vectors.values())
    assert parts.cohort[model.stem].shape == (8, 256)
    assert folder_files(world, jid) == []
    with sessions() as db:
        assert db.get(Job, uuid.UUID(score_id)) is not None
    # The host's progress file: numbers and model names only.
    text = (tmp_path / "progress.log").read_text()
    assert "VOICE HOST model" in text and "peak_mb" in text
    for secret in (str(world["cid"]), str(world["asha"].id), str(jid), "2/12/26"):
        assert secret not in text
