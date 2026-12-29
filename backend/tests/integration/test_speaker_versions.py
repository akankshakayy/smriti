"""A new speaker version (plan 10.58): queued once, claimed by the R730 host with the
service token, turns back (numbers only), open-set voice matching of every voice against
every enrolled person (a name only when clear), shown beside the current speakers; the
current version, speaker names and suggestions are never touched. Synthetic audio."""

import base64
import io
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    SpeakerName,
    TrackSource,
)
from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue
from smriti_backend.ops.voice_check import queue_speaker_version
from smriti_backend.orgs.models import Organization
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.remote_asr import api as remote_api
from smriti_backend.remote_asr.service import bootstrap_token
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.models import SpeakerSuggestion, VoiceProfile
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.storage import LocalFileStorage
from smriti_worker.speaker_version import run as match_voices

from .conftest import MakeActor

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes(range(32))).decode()
TOKEN = "swt_test_eko_" + "c" * 40
RATE = 16_000
MODEL = "fake:tones"
VOICES = {200: [1.0, 0.0, 0.0], 400: [0.0, 1.0, 0.0], 700: [0.0, 0.0, 1.0]}


class ToneExtractor:
    model_name = MODEL

    def embed(self, pcm: np.ndarray) -> list[float] | None:
        if pcm is None or not len(pcm):
            return None
        spectrum = np.abs(np.fft.rfft(pcm.astype("float32")))
        freq = float(np.argmax(spectrum)) * RATE / len(pcm)
        return VOICES[min(VOICES, key=lambda f: abs(f - freq))]


def wav(tones: list[tuple[int, float]]) -> bytes:
    parts = []
    for freq, seconds in tones:
        t = np.arange(int(seconds * RATE)) / RATE
        parts.append((8000 * np.sin(2 * np.pi * freq * t)).astype(np.int16))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.concatenate(parts).tobytes())
    return out.getvalue()


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICEPRINT_KEY", KEY)
    monkeypatch.setenv("SPEAKER_MATCH_MIN_SPEECH", "5")
    get_settings.cache_clear()


@pytest.fixture
def world(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> dict[str, Any]:
    from smriti_backend.jobs import get_job_queue

    store = LocalFileStorage(tmp_path / "storage")
    monkeypatch.setattr(remote_api, "get_storage", lambda: store)
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    client.app.dependency_overrides[get_job_queue] = lambda: queue  # type: ignore[attr-defined]
    owner, viewer, asha, ravi = (make_actor(n) for n in ("owner", "viewer", "asha", "ravi"))
    with sessions.begin() as db:
        assert bootstrap_token(db, TOKEN) == "created"
        c = Conversation(
            title=" 2/12/26 ",
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
            expected_speakers=3,
        )
        db.add(c)
        db.flush()
        key = f"conversations/{c.id}/audio/mic.wav"
        # 0-20 s Asha's voice (200 Hz), 20-30 s someone not enrolled (700 Hz).
        store.save(key, wav([(200, 20.0), (700, 10.0)]))
        db.add(
            AudioTrack(
                conversation_id=c.id,
                source=TrackSource.MIC,
                storage_key=key,
                content_type="audio/wav",
                size_bytes=1,
                sha256="0" * 64,
            )
        )
        db.add(
            SpeakerName(
                conversation_id=c.id,
                speaker_label="Speaker 1",
                user_id=owner.id,
                display_name="owner",
            )
        )
        for person, voice in ((asha, VOICES[200]), (ravi, VOICES[400])):
            db.add(
                VoiceProfile(
                    user_id=person.id,
                    embedding_encrypted=crypto.encrypt_vector(voice, person.id, get_settings()),
                    model=MODEL,
                    dimension=3,
                    samples=1,
                    enrolled_seconds=40.0,
                    consent_version="test",
                    consent_at=datetime.now(UTC),
                )
            )
        # Long measurements waiting: stopped so the version is not held up.
        queue.enqueue("voice_eval", {}, session=db)
        cid = c.id
    from smriti_backend.access.models import AccessLevel, ConversationAccess

    with sessions.begin() as db:
        db.add(ConversationAccess(conversation_id=cid, user_id=viewer.id, level=AccessLevel.VIEWER))
    return {
        "cid": cid,
        "owner": owner,
        "viewer": viewer,
        "asha": asha,
        "store": store,
        "queue": queue,
    }


def bearer() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_new_speaker_version_end_to_end(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    cid, queue = world["cid"], world["queue"]
    with sessions.begin() as db:
        org = db.scalars(select(Organization.id).where(Organization.is_operator.is_(True))).one()
        out = queue_speaker_version(db, queue, org, "2/12/26")
    assert out == {
        "status": "queued",
        "target_speakers": 3,
        "model": "pyannote/speaker-diarization-community-1",
        "measurements_stopped": 1,
    }
    with sessions.begin() as db:  # once only
        assert queue_speaker_version(db, queue, org, "2/12/26")["status"] == "already on its way"

    shown = client.get(f"/conversations/{cid}/speaker-versions", headers=world["viewer"].headers)
    assert shown.status_code == 200 and shown.json()[0]["status"] == "queued"
    # The app's own worker never takes the host's job.
    assert queue.claim_next(["voice_eval", "diarize_candidate", "match_candidate"]) is None

    claim = client.post("/worker/transcription/claim?stage=diarize_candidate", headers=bearer())
    assert claim.status_code == 200, claim.text
    job = claim.json()
    assert job["num_speakers_hint"] == 3 and len(job["tracks"]) == 1
    audio = client.get(
        f"/worker/transcription/jobs/{job['job_id']}/tracks/{job['tracks'][0]['track_id']}",
        headers={**bearer(), "X-Lease-Token": job["lease_token"]},
    )
    assert audio.status_code == 200 and audio.content[:4] == b"RIFF"
    assert (
        client.get(f"/conversations/{cid}/speaker-versions", headers=world["owner"].headers).json()[
            0
        ]["status"]
        == "separating"
    )
    bad = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/diarization",
        json={
            "lease_token": job["lease_token"],
            "model": "m",
            "turns": {"mic": [[0, 1000, 0]]},
            "metrics": {"x": "text"},
        },
        headers=bearer(),
    )
    assert bad.status_code == 422
    sent = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/diarization",
        json={
            "lease_token": job["lease_token"],
            "model": "pyannote/speaker-diarization-community-1",
            "turns": {"mic": [[0, 20000, 0], [20000, 30000, 1]]},
            "metrics": {"wall_seconds": 12.5, "mic_voices_free": 2},
        },
        headers=bearer(),
    )
    assert sent.status_code == 202, sent.text
    with sessions() as db:
        version = db.scalars(select(SpeakerVersion)).one()
        assert version.status == "matching" and version.summary["voices_found"] == 2
        match = db.scalars(select(Job).where(Job.stage == "match_candidate")).one()
        assert match.status == JobStatus.PENDING
        assert db.scalar(select(Job.status).where(Job.stage == "voice_eval")) == JobStatus.CANCELLED

    result = match_voices(version.id, sessions, world["store"], get_settings(), ToneExtractor())
    assert result is not None
    assert result["matching"]["speakers"] == 2 and result["matching"]["named"] == 1
    assert result["matching"]["unknown"] == 1 and result["matching"]["enrolled_people"] == 2

    voices = client.get(
        f"/conversations/{cid}/speaker-versions", headers=world["owner"].headers
    ).json()[0]
    assert voices["status"] == "ready"
    first, second = voices["voices"]
    assert first["label"] == "Voice 1" and first["name"] == "asha"
    assert first["sureness"] in ("sure", "likely") and first["seconds"] == 20.0
    assert 1 <= len(first["clips"]) <= 3
    assert all(c["end_ms"] - c["start_ms"] <= 5000 for c in first["clips"])
    assert second["name"] is None and second["sureness"] == "unknown"
    assert second["reason"] == "not_enrolled"
    # The current speakers are untouched: no suggestions, the confirmed name kept.
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(SpeakerSuggestion)) == 0
        assert db.get(SpeakerName, (cid, "Speaker 1")) is not None


def test_a_failed_host_run_fails_the_version_without_transcribing(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    with sessions.begin() as db:
        org = db.scalars(select(Organization.id).where(Organization.is_operator.is_(True))).one()
        queue_speaker_version(db, world["queue"], org, "2/12/26")
    job = client.post(
        "/worker/transcription/claim?stage=diarize_candidate", headers=bearer()
    ).json()
    r = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/fail",
        json={"lease_token": job["lease_token"], "error": "MemoryError", "retryable": False},
        headers=bearer(),
    )
    assert r.status_code == 200 and r.json()["status"] == "failed"
    with sessions() as db:
        version = db.scalars(select(SpeakerVersion)).one()
        assert version.status == "failed" and version.error == "MemoryError"
        stages = set(db.scalars(select(Job.stage)))
        assert "transcribe" not in stages and "match_candidate" not in stages
    # Viewers see it; nobody outside the meeting does.
    assert (
        client.get(
            f"/conversations/{world['cid']}/speaker-versions", headers=world["asha"].headers
        ).status_code
        == 404
    )
    _ = uuid


def test_joint_version_splits_merges_and_names_once(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    """10.66: the base diarizer put Asha and Ravi in one voice (0-40 s) and split Asha
    (40-60 s) into another: the joint version splits, merges and names each once."""
    import json

    from smriti_backend.notifications.models import Notification
    from smriti_backend.ops.voice_check import queue_joint_version
    from smriti_backend.speaker_versions.service import JOINT, joint_of
    from smriti_worker import joint_version

    cid, store, queue = world["cid"], world["store"], world["queue"]
    with sessions.begin() as db:
        track = db.scalars(select(AudioTrack).where(AudioTrack.conversation_id == cid)).one()
        store.save(track.storage_key, wav([(200, 20.0), (400, 20.0), (200, 20.0)]), overwrite=True)
        base = SpeakerVersion(
            conversation_id=cid, model="pyannote/speaker-diarization-community-1",
            status="ready", speakers=[{"label": "Voice 1"}, {"label": "Voice 2"}], summary={},
        )  # fmt: skip
        db.add(base)
        db.flush()
        key = f"conversations/{cid}/speaker_versions/{base.id}.json"
        turns = [
            {"source": "mic", "start_ms": 0, "end_ms": 40_000, "label": "Voice 1"},
            {"source": "mic", "start_ms": 40_000, "end_ms": 60_000, "label": "Voice 2"},
        ]
        store.save(key, json.dumps({"turns": turns}).encode())
        base.turns_key = key
        base_id = base.id
    with sessions.begin() as db:
        assert queue_joint_version(db, queue, cid)["status"] == "queued"
    with sessions.begin() as db:
        assert queue_joint_version(db, queue, cid)["status"] == "already made"
        base = db.get(SpeakerVersion, base_id)
        assert base is not None
        joint = joint_of(db, base)
        assert joint is not None and joint.status == "matching"
        job = db.scalars(select(Job).where(Job.id == joint.job_id)).one()
        assert job.stage == "match_candidate" and job.payload["joint"] is True
        joint_id = joint.id

    result = joint_version.run(joint_id, sessions, store, get_settings(), ToneExtractor())
    joint_version.notify_owner(sessions, joint_id)
    assert result is not None
    m = result["matching"]
    assert m["method"] == JOINT and m["splits"] == 1 and m["merges"] == 1
    assert m["speakers"] == 2 and m["named"] == 2 and m["voices_before"] == 2

    shown = client.get(f"/conversations/{cid}/speaker-versions", headers=world["owner"].headers)
    newest = shown.json()[0]
    assert newest["id"] == str(joint_id) and newest["summary"]["method"]["name"] == JOINT
    names = sorted(v["name"] for v in newest["voices"])
    assert names == ["asha", "ravi"]
    with sessions() as db:
        joint = db.get(SpeakerVersion, joint_id)
        base = db.get(SpeakerVersion, base_id)
        assert joint is not None and base is not None
        assert joint.turns_key != base.turns_key  # its own file; the base is untouched
        with store.open(base.turns_key) as f:
            assert len(json.loads(f.read())["turns"]) == 2
        with store.open(joint.turns_key) as f:
            labels = {t["label"] for t in json.loads(f.read())["turns"]}
        assert len(labels) == 2
        note = db.scalars(
            select(Notification).where(Notification.kind == "speaker_version_ready")
        ).one()
        assert note.user_id == world["owner"].id and note.payload["counts"]["named"] == 2
        assert set(note.payload) == {"version_id", "counts"}  # numbers and ids only
        # Nothing about the current speakers changed.
        assert db.scalar(select(func.count()).select_from(SpeakerSuggestion)) == 0


def test_joint_default_needs_the_switch_and_the_answer_key_gate(
    sessions: sessionmaker[Session], world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from smriti_backend.answer_key.models import AnswerKeyScore
    from smriti_backend.speaker_versions.promotion import joint_default

    cid = world["cid"]
    with sessions() as db:
        org = db.scalars(select(Organization.id).where(Organization.is_operator.is_(True))).one()
        assert joint_default(db, org, get_settings())[0] is False  # switch off
    monkeypatch.setenv("SPEAKER_JOINT_DEFAULT", "true")
    get_settings.cache_clear()
    with sessions() as db:
        ok, why = joint_default(db, org, get_settings())
        assert ok is False and "no answer-key score" in why["gate"]
    with sessions.begin() as db:
        db.add(AnswerKeyScore(conversation_id=cid, key_number=1, kind="speaker_version",
                              result={"method": "joint", "named_seconds": 600.0,
                                      "wrong_rate": 0.05}))  # fmt: skip
    with sessions() as db:
        ok, why = joint_default(db, org, get_settings())
        assert ok is False and why["gate"] == "too many wrong names"
    with sessions.begin() as db:
        db.add(AnswerKeyScore(conversation_id=cid, key_number=2, kind="speaker_version",
                              result={"method": "joint", "named_seconds": 600.0,
                                      "wrong_rate": 0.015}))  # fmt: skip
    with sessions() as db:
        ok, why = joint_default(db, org, get_settings())
        assert ok is True and why["gate"] == "passed"


def test_joint_targets_by_title_and_latest(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    from smriti_backend.ops.voice_check import joint_targets, queue_joint_version

    with sessions.begin() as db:
        org = db.scalars(select(Organization.id).where(Organization.is_operator.is_(True))).one()
        got = joint_targets(db, org, "2/12/26, nobody's title, latest:1")
        assert got == [world["cid"], None, world["cid"]]
        # No ready diarizer version yet: a pyannote one is queued first.
        out = queue_joint_version(db, world["queue"], world["cid"])
        assert out["status"] == "diarizer first: queued"
    with sessions.begin() as db:
        assert queue_joint_version(db, world["queue"], world["cid"])["status"] == (
            "speaker version on its way"
        )


def test_time_left_comes_from_earlier_versions(sessions: sessionmaker[Session]) -> None:
    """10.71: length of the recording x the median speed of finished versions."""
    from smriti_backend.auth.service import create_local_user
    from smriti_backend.conversations.models import Transcript, TranscriptKind, TranscriptSegment
    from smriti_backend.speaker_versions.service import DIARIZE_STAGE, timing

    began = datetime(2026, 12, 29, 7, 46, tzinfo=UTC)
    with sessions.begin() as db:
        user = create_local_user(db, username="timing", password="x" * 12)
        c = Conversation(title="T", owner_id=user.id, meeting_type=MeetingType.IN_ROOM)
        db.add(c)
        db.flush()
        t = Transcript(conversation_id=c.id, kind=TranscriptKind.DIARIZED)
        db.add(t)
        db.flush()
        db.add(TranscriptSegment(conversation_id=c.id, transcript_id=t.id, start_ms=0,
                                 end_ms=3_600_000, text="x"))  # fmt: skip
        job = Job(stage=DIARIZE_STAGE, payload={}, conversation_id=c.id, max_attempts=1)
        db.add(job)
        db.flush()
        now = SpeakerVersion(conversation_id=c.id, model="m", status="separating", job_id=job.id)
        done = SpeakerVersion(conversation_id=c.id, model="m", status="ready",
                              summary={"separation": {"rtf": 0.5}})  # fmt: skip
        db.add_all([now, done])
        db.flush()
        assert timing(db, now) == (None, None)  # not started yet
        job.first_started_at = began
        db.flush()
        started, expected = timing(db, now)
        assert started == began and expected is not None
        assert (expected - began).total_seconds() == 1800
        now.status = "matching"
        assert timing(db, now) == (began, None)


def test_a_version_as_live_meetings_are_separated_has_its_own_stage(
    sessions: sessionmaker[Session],
) -> None:
    """10.72: the pyannote runner never claims it, and it can wait beside a pyannote one."""
    from smriti_backend.auth.service import create_local_user
    from smriti_backend.remote_asr.service import REMOTE_STAGES
    from smriti_backend.speaker_versions import service

    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=1)
    with sessions.begin() as db:
        user = create_local_user(db, username="live-sep", password="x" * 12)
        c = Conversation(title="T", owner_id=user.id, meeting_type=MeetingType.IN_ROOM)
        db.add(c)
        db.flush()
        service.request(db, queue, c)
        version, state = service.request(db, queue, c, model=service.LIVE)
        assert version is not None and state == "queued"
        stages = set(db.scalars(select(Job.stage).where(Job.conversation_id == c.id)))
    assert stages == {"diarize_candidate", "separate_live"} <= set(REMOTE_STAGES)


def test_versions_named_with_an_older_voice_model_are_matched_again_once(
    sessions: sessionmaker[Session],
) -> None:
    """10.73: same turns, new names; its old joint version no longer counts as its own."""
    from smriti_backend.auth.service import create_local_user
    from smriti_backend.speaker_versions import service

    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=1)
    with sessions.begin() as db:
        user = create_local_user(db, username="rematch", password="x" * 12)
        c = Conversation(title="T", owner_id=user.id, meeting_type=MeetingType.IN_ROOM)
        db.add(c)
        db.flush()
        base = SpeakerVersion(
            conversation_id=c.id, model=service.PYANNOTE, status="ready", turns_key="k",
            speakers=[], summary={"matching": {"voice_model": "old"}},
        )  # fmt: skip
        db.add(base)
        db.flush()
        joint = SpeakerVersion(
            conversation_id=c.id, model=service.PYANNOTE, status="ready", turns_key="j",
            speakers=[], summary={"method": {"name": "joint"}, "base_version": str(base.id),
                                  "matching": {"voice_model": "old"}},
        )  # fmt: skip
        db.add(joint)
        db.flush()
        assert service.joint_of(db, base) is joint
        assert service.rematch_outdated(db, queue, c.id, "new") == 1
        assert base.status == "matching" and joint.status == "ready"
        assert service.rematch_outdated(db, queue, c.id, "new") == 0
        base.status, base.summary = "ready", {"matching": {"voice_model": "new"}}
        db.flush()
        assert service.joint_of(db, base) is None
