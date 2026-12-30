"""Stopping a pipeline and the Indic worker (10.17), with synthetic data only.

- Cancel: owner or an admin of the organization; pending and running stages become
  cancelled (not failed); a stopped stage starts again, transcription with a chosen
  provider; audited.
- The Indic worker: delegation when it is alive (Whisper with `worker_down` when it
  is not; `not_licensed` outside the operator organization); its service token only
  claims its organization's remote jobs, fetches their audio while holding the lease
  and sends results; the embeddings are used for voice matching and never stored;
  the result becomes a raw version (provider indic_worker, peak memory, threads),
  diarize reuses its turns and normalizes the text (raw untouched), and
  identify_speakers never suggests from the worker's per-speaker scores (10.36: they
  cannot leave out faint or overlapping lines); it decides from the audio.
- Hand-over to the fallback when the worker is down, and the time limit of remote jobs.
- The one-time start-up action finds exactly one meeting by title and owner.
"""

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog, AuditOutcome
from smriti_backend.auth.models import Role
from smriti_backend.auth.service import create_local_user
from smriti_backend.context.models import GlossaryTerm
from smriti_backend.conversations.levels import SegmentLevel
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue
from smriti_backend.metrics.meeting import Rates, meeting_metrics
from smriti_backend.metrics.models import TranscriptionRun
from smriti_backend.notifications.models import Notification
from smriti_backend.ops.one_shot import ops_retranscribe
from smriti_backend.orgs.models import Organization
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.remote_asr import api as remote_api
from smriti_backend.remote_asr.models import ServiceToken
from smriti_backend.remote_asr.service import (
    REMOTE_STAGE,
    bootstrap_token,
    hand_over_stale,
)
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.models import (
    MeetingAttendee,
    SpeakerMatchResult,
    SpeakerSuggestion,
    VoiceProfile,
)
from smriti_backend.storage import LocalFileStorage
from smriti_worker.diarize import diarize_conversation
from smriti_worker.ingest import ingest_transcription
from smriti_worker.remote import delegate
from smriti_worker.speakers import identify_speakers

from .conftest import PASSWORD, Actor, MakeActor

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes(range(32))).decode()
TOKEN = "swt_test_eko_" + "a" * 40
ACME_TOKEN = "swt_test_acme_" + "b" * 40
AUDIO = b"RIFF-synthetic-audio-bytes"
EMB_MODEL = "sherpa-onnx:test-embedding"
# Distinctive numbers: never to be found in anything stored.
VOICE = [0.6123456, 0.7234567, 0.3198765, 0.0401234, 0.0, 0.0, 0.0, 0.0]
OTHER = [0.0, 0.0, 0.0, 0.0, 0.7071067, 0.7071067, 0.0, 0.0]


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICEPRINT_KEY", KEY)
    monkeypatch.setenv("SPEAKER_MATCH_THRESHOLD", "0.5")
    monkeypatch.setenv("SPEAKER_MATCH_MIN_SECONDS", "1")
    get_settings.cache_clear()


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> LocalFileStorage:
    store = LocalFileStorage(tmp_path / "storage")
    monkeypatch.setattr(remote_api, "get_storage", lambda: store)
    return store


@pytest.fixture
def queue(client: TestClient, sessions: sessionmaker[Session]) -> PostgresJobQueue:
    """The test database's queue, also for the API (claims run on the queue's own
    sessions, which must not reach the dev database)."""
    from smriti_backend.jobs import get_job_queue

    q = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    client.app.dependency_overrides[get_job_queue] = lambda: q  # type: ignore[attr-defined]
    return q


def login(client: TestClient, username: str, user_id: uuid.UUID) -> Actor:
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    t = r.json()
    return Actor(
        user_id, username, {"Authorization": f"Bearer {t['access_token']}"}, t["refresh_token"]
    )


def meeting(
    sessions: sessionmaker[Session], storage: LocalFileStorage, owner: uuid.UUID, title: str
) -> uuid.UUID:
    with sessions.begin() as db:
        c = Conversation(
            title=title,
            owner_id=owner,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )
        db.add(c)
        db.flush()
        key = f"conversations/{c.id}/audio/mic.wav"
        storage.save(key, AUDIO)
        db.add(
            AudioTrack(
                conversation_id=c.id,
                source=TrackSource.MIC,
                storage_key=key,
                content_type="audio/wav",
                size_bytes=len(AUDIO),
                sha256="0" * 64,
            )
        )
        return c.id


@pytest.fixture
def world(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
) -> dict[str, Any]:
    alice, bob, asha = make_actor("alice"), make_actor("bob"), make_actor("asha")
    root = make_actor("root", Role.ADMIN)
    with sessions.begin() as db:
        acme = Organization(slug="acme", name="Acme")
        db.add(acme)
        db.flush()
        acme_admin = create_local_user(
            db, username="acme.admin", password=PASSWORD, role=Role.ADMIN, organization_id=acme.id
        ).id
        mallory = create_local_user(
            db, username="mallory", password=PASSWORD, organization_id=acme.id
        ).id
        acme_id = acme.id
        assert bootstrap_token(db, TOKEN) == "created"
        db.add(GlossaryTerm(term="AePS", aliases=["एईपीएस"], expansion="Aadhaar payments"))
    eko_meeting = meeting(sessions, storage, alice.id, "Weekly sync")
    acme_meeting = meeting(sessions, storage, mallory, "Acme sync")
    with sessions.begin() as db:
        bootstrap_token_for(db, ACME_TOKEN, acme_id)
        db.add(MeetingAttendee(conversation_id=eko_meeting, user_id=asha.id, display_name="asha"))
        db.add(
            VoiceProfile(
                user_id=asha.id,
                embedding_encrypted=crypto.encrypt_vector(VOICE, asha.id, get_settings()),
                model=EMB_MODEL,
                dimension=len(VOICE),
                samples=1,
                enrolled_seconds=40.0,
                consent_version="test",
                consent_at=datetime.now(UTC),
            )
        )
    return {
        "alice": alice,
        "bob": bob,
        "asha": asha,
        "root": root,
        "acme_admin": login(client, "acme.admin", acme_admin),
        "eko_meeting": eko_meeting,
        "acme_meeting": acme_meeting,
        "acme": acme_id,
    }


def bootstrap_token_for(db: Session, token: str, organization_id: uuid.UUID) -> None:
    from smriti_backend.remote_asr.service import token_hash

    db.add(
        ServiceToken(
            name="acme-worker",
            scope="transcription",
            token_sha256=token_hash(token),
            organization_id=organization_id,
        )
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def chain_settings(mode: str = "auto") -> Any:  # noqa: ANN401
    """The deployed chain. These tests check the automatic hand-over (ASR_FALLBACK_MODE
    =auto); the default, waiting for the worker (10.61), is in test_indic_outage.py."""
    return get_settings().model_copy(
        update={
            "asr_providers": ("indic_worker", "faster_whisper"),
            "voiceprint_key": None,
            "asr_fallback_mode": mode,
        }
    )


RESULT_TEXT = ["एईपीएस का काम पूरा हुआ", "ठीक है"]


def result_body(job: dict[str, Any], track_id: str) -> dict[str, Any]:
    return {
        "lease_token": job["lease_token"],
        "model": "indic-transcribe:core@test (cpu, float32)",
        "diarization_model": "sherpa-onnx:test-seg+test-embedding",
        "embedding_model": EMB_MODEL,
        "tracks": [
            {
                "track_id": track_id,
                "source": "mic",
                "language": "hi",
                "duration_ms": 10_000,
                "recognition_ms": 3_300,
                "segments": [
                    {
                        "start_ms": 0,
                        "end_ms": 5_000,
                        "text": RESULT_TEXT[0],
                        "speaker": 0,
                        "avg_logprob": -0.1053605,
                    },  # 10.37: sure (0.9)
                    {
                        "start_ms": 5_000,
                        "end_ms": 10_000,
                        "text": RESULT_TEXT[1],
                        "speaker": 1,
                        "avg_logprob": -1.6094379,
                    },  # unsure (0.2)
                ],
                "turns": [
                    {"start_ms": 0, "end_ms": 5_000, "speaker": 0},
                    {"start_ms": 5_000, "end_ms": 10_000, "speaker": 1},
                ],
                "speakers": [
                    {"speaker": 0, "seconds": 5.0, "embedding": VOICE},
                    {"speaker": 1, "seconds": 5.0, "embedding": OTHER},
                ],
                # 10.78: the separation library stopped twice; once a simpler way was used.
                "handled_windows": [
                    {"start_ms": 0, "end_ms": 4_000, "how": "retried"},
                    {"start_ms": 5_000, "end_ms": 9_000, "how": "simple"},
                ],
            }
        ],
        "metrics": {
            "audio_seconds": 10.0,
            "recognition_seconds": 3.3,
            "diarization_seconds": 0.8,
            "total_seconds": 5.0,
            "peak_memory_mb": 9216.5,
            "threads": 16,
            "real_time_factor": 0.33,
        },
    }


class Refuses:
    """A diarizer / embedding model that must not be used."""

    model_name = "must-not-run"

    def diarize(self, audio: object) -> list[object]:
        raise AssertionError("the worker's turns should have been used")

    def embed(self, pcm: object) -> list[float]:
        raise AssertionError("the stored scores should have been used")


# --- the whole Indic path ---------------------------------------------------------


def test_the_indic_worker_transcribes_and_the_pipeline_follows(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
) -> None:
    cid = world["eko_meeting"]
    settings = chain_settings()
    # Not seen yet: Whisper takes over, and says why.
    plan = delegate(sessions, queue, settings, cid, list(settings.asr_chain), None)
    assert (plan.delegated, plan.local) == (False, ["faster_whisper"])
    assert plan.attempts == [
        {"provider": "indic_worker", "outcome": "unavailable", "reason": "worker_down"}
    ]

    assert client.post("/worker/transcription/claim", headers=bearer(TOKEN)).status_code == 204
    plan = delegate(sessions, queue, settings, cid, list(settings.asr_chain), None)
    assert plan.delegated and plan.local == ["faster_whisper"]
    # Acme's worker never sees Eko's job.
    assert client.post("/worker/transcription/claim", headers=bearer(ACME_TOKEN)).status_code == 204
    claim = client.post("/worker/transcription/claim", headers=bearer(TOKEN))
    assert claim.status_code == 200, claim.text
    job = claim.json()
    assert job["conversation_id"] == str(cid) and job["pad_ms"] == 200
    assert job["max_cut_seconds"] == 29.5
    track_id = job["tracks"][0]["track_id"]
    url = f"/worker/transcription/jobs/{job['job_id']}/tracks/{track_id}"
    assert (
        client.get(url, headers={**bearer(TOKEN), "X-Lease-Token": str(uuid.uuid4())}).status_code
        == 409
    )
    assert (
        client.get(
            url, headers={**bearer(ACME_TOKEN), "X-Lease-Token": job["lease_token"]}
        ).status_code
        == 404
    )
    audio = client.get(url, headers={**bearer(TOKEN), "X-Lease-Token": job["lease_token"]})
    assert audio.status_code == 200 and audio.content == AUDIO
    beat = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/heartbeat",
        json={"lease_token": job["lease_token"]},
        headers=bearer(TOKEN),
    )
    assert beat.json() == {"continue": True}

    sent = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/result",
        json=result_body(job, track_id),
        headers=bearer(TOKEN),
    )
    assert sent.status_code == 202, sent.text
    # The embeddings were used and dropped: nowhere in Storage or the database.
    stored = "".join(p.read_text(errors="ignore") for p in storage._root.rglob("*.json"))
    assert '"embedding":' not in stored
    assert "0.6123456" not in stored and "0.7071067" not in stored
    with sessions() as db:
        assert db.get(Job, uuid.UUID(job["job_id"])).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]
        ingest = db.scalars(select(Job).where(Job.stage == "ingest_transcription")).one()
        payload = ingest.payload
        audits = db.scalars(
            select(AuditLog).where(AuditLog.resource_type.in_(["remote_job", "audio_track"]))
        ).all()
        assert {a.details.get("event") for a in audits} >= {"claimed", "result"}

    raw_id = ingest_transcription(
        cid, payload["result_key"], None, sessions, storage, queue, get_settings()
    )
    assert raw_id is not None and not storage.exists(payload["result_key"])
    with sessions() as db:
        raw = db.get(Transcript, raw_id)
        assert raw is not None and raw.provider == "indic_worker" and raw.fallback_reason is None
        run = db.scalars(
            select(TranscriptionRun).where(TranscriptionRun.transcript_id == raw_id)
        ).one()
        assert (run.peak_memory_mb, run.threads, run.recognition_ms) == (9216.5, 16, 3300)
        raw_text = [s.text for s in db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == raw_id)
            .order_by(TranscriptSegment.start_ms))]  # fmt: skip
    assert raw_text == RESULT_TEXT  # raw is exactly what the model said (rule 2)
    with sessions() as db:
        confidences = [s.confidence for s in db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == raw_id)
            .order_by(TranscriptSegment.start_ms))]  # fmt: skip
    assert confidences == [0.9, 0.2]  # 10.37: the worker's token probabilities

    diarized = diarize_conversation(cid, sessions, storage, Refuses(), queue)  # type: ignore[arg-type]
    assert diarized is not None
    with sessions() as db:
        lines = db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == diarized)
            .order_by(TranscriptSegment.start_ms)
        ).all()
        version = db.get(Transcript, diarized)
        assert version is not None and version.model == "sherpa-onnx:test-seg+test-embedding"
        record = json.loads(storage.open(version.raw_output_key).read())  # type: ignore[arg-type]
    assert [(s.speaker_label, s.text) for s in lines] == [
        ("Speaker 1", "AePS का काम पूरा हुआ"),  # glossary spelling (normalized version)
        ("Speaker 2", "ठीक है"),
    ]
    assert record["normalization"]["changed_segments"] == 1
    assert record["normalization"]["changes"] == {"glossary": 1}
    assert set(record["speaker_matches"]["labels"]) == {"Speaker 1", "Speaker 2"}

    with sessions.begin() as db:  # what measure_levels stores (the test audio is not real)
        for line in lines:
            db.add(SegmentLevel(segment_id=line.id, conversation_id=cid, level_dbfs=-20.0))

    # 10.78: the meeting page names the stretch separated in a simpler way, and it still
    # does after a person corrected a line (below: the corrected version keeps it).
    def simple() -> object:
        page = client.get(f"/conversations/{cid}", headers=world["alice"].headers)
        return page.json()["simple_separation"]

    stretch = [{"source": "mic", "start_ms": 5_000, "end_ms": 9_000, "how": "simple"}]
    assert simple() == stretch

    # A few seconds per speaker: the stored scores are not used, so nothing is suggested.
    made = identify_speakers(cid, sessions, storage, get_settings(), Refuses())  # type: ignore[arg-type]
    assert made == 0
    with sessions() as db:
        assert db.scalars(select(SpeakerSuggestion)).all() == []
        results = db.scalars(select(SpeakerMatchResult)).all()
        assert results and {r.outcome for r in results} == {"unknown"}
        m = meeting_metrics(db, [cid], Rates.of(get_settings()))[cid]
    assert m["transcription"]["provider"] == "indic_worker"
    assert m["speed"]["peak_memory_mb"] == 9216.5 and m["speed"]["threads"] == 16
    assert m["speed"]["recognition_ms"] == 3300

    # 10.37: the unsure line (its raw line's confidence) reads "[unclear]", with the
    # model's text kept for "show what the model heard"; a person's correction clears it.
    shown = client.get(f"/conversations/{cid}/segments", headers=world["alice"].headers).json()
    shown.sort(key=lambda x: x["start_ms"])
    assert [(x["line_confidence"], x["unclear"], x["unclear_reason"]) for x in shown] == [
        (0.9, False, None),
        (0.2, True, "low_confidence"),
    ]
    assert shown[1]["text"] == "ठीक है"
    fixed = client.patch(
        f"/conversations/{cid}/segments/{shown[1]['id']}",
        json={"text": "ठीक है, चलो"},
        headers=world["alice"].headers,
    )
    assert fixed.status_code == 200, fixed.text
    shown = client.get(f"/conversations/{cid}/segments", headers=world["alice"].headers).json()
    assert not any(x["unclear"] for x in shown)
    assert simple() == stretch


def test_a_meeting_of_another_organization_is_not_sent_to_the_indic_worker(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    client.post("/worker/transcription/claim", headers=bearer(ACME_TOKEN))  # Acme's worker alive
    settings = chain_settings()
    plan = delegate(
        sessions, queue, settings, world["acme_meeting"], list(settings.asr_chain), None
    )
    assert not plan.delegated
    assert plan.attempts[0]["reason"] == "not_licensed"


def test_service_tokens_are_checked_revocable_and_audited(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    assert client.post("/worker/transcription/claim").status_code == 401
    assert client.post("/worker/transcription/claim", headers=bearer("nope")).status_code == 401
    # A user's login token is not a service token.
    assert (
        client.post("/worker/transcription/claim", headers=world["alice"].headers).status_code
        == 401
    )
    root, acme = world["root"].headers, world["acme_admin"].headers
    assert client.get("/admin/service-tokens", headers=world["alice"].headers).status_code == 403
    [mine] = client.get("/admin/service-tokens", headers=root).json()
    assert mine["name"] == "indic-worker" and "token" not in json.dumps(mine).replace("tokens", "")
    assert (
        client.post(f"/admin/service-tokens/{mine['id']}/revoke", headers=acme).status_code == 404
    )
    assert client.post(f"/admin/service-tokens/{mine['id']}/revoke", headers=root).json()[
        "revoked_at"
    ]
    assert client.post("/worker/transcription/claim", headers=bearer(TOKEN)).status_code == 401
    with sessions.begin() as db:
        assert bootstrap_token(db, TOKEN) == "revoked"  # stays revoked
        denied = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "service_token", AuditLog.outcome == AuditOutcome.DENIED
            )
        ).all()
        assert len(denied) >= 3
        assert db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "service_token", AuditLog.action == "delete"
            )
        ).one()


# --- cancelling and starting again --------------------------------------------------


def test_cancel_stops_the_pipeline_for_the_owner_or_an_admin(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    cid = world["eko_meeting"]
    from smriti_backend.access.models import AccessLevel, ConversationAccess

    with sessions.begin() as db:
        db.add(
            ConversationAccess(
                conversation_id=cid,
                user_id=world["bob"].id,
                level=AccessLevel.EDITOR,
                granted_by=world["alice"].id,
            )
        )
    first = queue.enqueue("transcribe", {"conversation_id": str(cid)})
    queue.claim_next()  # running
    second = queue.enqueue("diarize", {"conversation_id": str(cid)})

    def cancel(who: Actor, cid: uuid.UUID = cid) -> Any:  # noqa: ANN401
        return client.post(f"/conversations/{cid}/pipeline/cancel", headers=who.headers)

    assert cancel(world["bob"]).status_code == 403  # an editor, not the owner
    assert cancel(world["asha"]).status_code == 404  # no access: not revealed
    assert cancel(world["acme_admin"]).status_code == 404  # another organization
    r = cancel(world["alice"])
    assert r.status_code == 200
    assert {c["was"] for c in r.json()["cancelled"]} == {"running", "pending"}
    with sessions() as db:
        for jid in (first, second):
            job = db.get(Job, jid)
            assert job is not None and job.status == JobStatus.CANCELLED
            assert job.cancelled_by == world["alice"].id
    assert cancel(world["alice"]).status_code == 409  # nothing left to stop
    status = client.get(f"/conversations/{cid}/status", headers=world["alice"].headers).json()
    assert status["state"] == "cancelled"
    assert {s["stage"]: s["state"] for s in status["stages"]}["transcribe"] == "cancelled"
    # An admin of the organization may stop it too (without reading anything).
    queue.enqueue("screen", {"conversation_id": str(cid)})
    assert cancel(world["root"]).status_code == 200
    with sessions() as db:
        assert (
            len(db.scalars(select(AuditLog).where(AuditLog.resource_type == "pipeline")).all()) == 2
        )


def test_a_stopped_transcription_starts_again_with_a_chosen_provider(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    cid = world["eko_meeting"]
    with sessions.begin() as db:
        raw = Transcript(
            conversation_id=cid, kind=TranscriptKind.RAW_ASR, provider="faster_whisper"
        )
        db.add(raw)
        db.flush()
        raw_id = raw.id
    queue.enqueue("transcribe", {"conversation_id": str(cid), "replaces": str(raw_id)})
    queue.enqueue("summarize", {"conversation_id": str(cid)})
    alice = world["alice"].headers
    assert client.post(f"/conversations/{cid}/pipeline/cancel", headers=alice).status_code == 200
    url = f"/conversations/{cid}/stages/transcribe/retry"
    assert client.post(url, json={"providers": ["whisper_xl"]}, headers=alice).status_code == 422
    bad = client.post(
        f"/conversations/{cid}/stages/summarize/retry",
        json={"providers": ["faster_whisper"]},
        headers=alice,
    )
    assert bad.status_code == 422
    out = client.post(url, json={"providers": ["faster_whisper"]}, headers=alice)
    assert out.status_code == 200, out.text
    with sessions() as db:
        newest = db.scalars(
            select(Job).where(Job.stage == "transcribe").order_by(Job.created_at.desc())
        ).first()
        assert newest is not None and newest.status == JobStatus.PENDING
        assert newest.payload["providers"] == ["faster_whisper"]
        assert newest.payload["replaces"] == str(raw_id)  # a new version next to it
    # Running again now: only a failed or cancelled stage can be queued.
    assert client.post(url, headers=alice).status_code == 409
    # A stopped later stage starts again as it was.
    assert (
        client.post(f"/conversations/{cid}/stages/summarize/retry", headers=alice).status_code
        == 200
    )


def test_a_cancelled_remote_job_tells_the_worker_to_stop(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    cid = world["eko_meeting"]
    client.post("/worker/transcription/claim", headers=bearer(TOKEN))
    settings = chain_settings()
    assert delegate(sessions, queue, settings, cid, list(settings.asr_chain), None).delegated
    job = client.post("/worker/transcription/claim", headers=bearer(TOKEN)).json()
    assert (
        client.post(
            f"/conversations/{cid}/pipeline/cancel", headers=world["alice"].headers
        ).status_code
        == 200
    )
    beat = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/heartbeat",
        json={"lease_token": job["lease_token"]},
        headers=bearer(TOKEN),
    )
    assert beat.json() == {"continue": False}
    late = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/result",
        json=result_body(job, job["tracks"][0]["track_id"]),
        headers=bearer(TOKEN),
    )
    assert late.status_code == 409  # nothing is recorded over a cancellation


# --- the worker is down -----------------------------------------------------------------


def test_remote_jobs_go_to_whisper_while_the_worker_is_down_and_have_a_time_limit(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    cid = world["eko_meeting"]
    client.post("/worker/transcription/claim", headers=bearer(TOKEN))
    settings = chain_settings()
    assert delegate(sessions, queue, settings, cid, list(settings.asr_chain), None).delegated
    with sessions.begin() as db:
        # The worker went quiet and the job has waited too long.
        db.execute(update(ServiceToken).values(last_seen_at=datetime.now(UTC) - timedelta(hours=1)))
        db.execute(update(Job).where(Job.stage == REMOTE_STAGE).values(
            created_at=datetime.now(UTC) - timedelta(hours=1)))  # fmt: skip
        assert hand_over_stale(db, queue, settings) == 1
    with sessions() as db:
        remote = db.scalars(select(Job).where(Job.stage == REMOTE_STAGE)).one()
        assert remote.status == JobStatus.CANCELLED
        fallback = db.scalars(
            select(Job).where(Job.stage == "transcribe", Job.status == JobStatus.PENDING)
        ).one()
        assert fallback.payload["providers"] == ["faster_whisper"]
        assert fallback.payload["prior_attempts"][0]["reason"] == "worker_down"
        assert db.scalars(select(Notification).where(Notification.kind == "asr_fallback")).all()

    # A running remote job past its stage's time limit fails.
    queue.enqueue(REMOTE_STAGE, {"conversation_id": str(cid), "fallbacks": []})
    client.post("/worker/transcription/claim", headers=bearer(TOKEN))
    with sessions.begin() as db:
        db.execute(update(Job).where(Job.stage == REMOTE_STAGE, Job.status == JobStatus.RUNNING)
                   .values(started_at=datetime.now(UTC) - timedelta(days=1)))  # fmt: skip
        hand_over_stale(db, queue, settings)
    with sessions() as db:
        timed_out = db.scalars(
            select(Job).where(Job.stage == REMOTE_STAGE, Job.status == JobStatus.FAILED)
        ).one()
        assert "StageTimeLimitError" in (timed_out.last_error or "")


# --- the one-time action -------------------------------------------------------------


def test_the_one_time_action_needs_exactly_one_meeting(
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
) -> None:
    request = json.dumps({"title": "1/12/26", "owner": "alice", "providers": ["indic_worker"]})
    settings = get_settings().model_copy(
        update={"ops_retranscribe": request, "asr_providers": ("indic_worker", "faster_whisper")}
    )
    assert ops_retranscribe(sessions, queue, settings).startswith("0 matching")
    one = meeting(sessions, storage, world["alice"].id, "1/12/26")
    two = meeting(sessions, storage, world["alice"].id, "1/12/26")
    assert ops_retranscribe(sessions, queue, settings).startswith("2 matching")
    with sessions.begin() as db:
        db.delete(db.get(Conversation, two))
    running = queue.enqueue("transcribe", {"conversation_id": str(one)})
    queue.claim_next()
    outcome = ops_retranscribe(sessions, queue, settings)
    assert outcome.startswith(f"1 matching meeting ({one}): 1 job(s) cancelled")
    assert "1/12/26" not in outcome  # never the title
    with sessions() as db:
        assert db.get(Job, running).status == JobStatus.CANCELLED  # type: ignore[union-attr]
        queued = db.scalars(
            select(Job).where(Job.stage == "transcribe", Job.status == JobStatus.PENDING)
        ).one()
        assert queued.payload["providers"] == ["indic_worker"]
    assert ops_retranscribe(sessions, queue, settings) == "already done"


def test_a_stage_waiting_for_the_ai_usage_limit_says_until_when(
    client: TestClient, world: dict[str, Any], queue: PostgresJobQueue
) -> None:
    cid = world["eko_meeting"]
    job_id = queue.enqueue("summarize", {"conversation_id": str(cid)})
    claimed = queue.claim_next()
    assert claimed is not None and claimed.id == job_id
    until = datetime(2030, 1, 1, 9, 31, tzinfo=UTC)
    assert queue.mark_waiting(claimed, until)
    body = client.get(f"/conversations/{cid}/status", headers=world["alice"].headers).json()
    summarize = next(s for s in body["stages"] if s["stage"] == "summarize")
    assert (summarize["state"], summarize["waiting_for"]) == ("pending", "ai_usage_limit")
    assert summarize["waiting_until"].startswith("2030-01-01T09:31")
    assert summarize["error"] is None and summarize["attempts"] == 0


def test_the_one_time_action_queues_a_failed_stage_again_once(
    world: dict[str, Any], sessions: sessionmaker[Session], queue: PostgresJobQueue
) -> None:
    from smriti_backend.ops.one_shot import ops_run_stages

    cid = world["eko_meeting"]
    failed = queue.enqueue("summarize", {"conversation_id": str(cid)}, max_attempts=1)
    claimed = queue.claim_next()
    assert claimed is not None and claimed.id == failed
    queue.mark_failed(claimed, "ClaudeUsageLimitError", retryable=False)
    request = json.dumps({"conversation_id": str(cid), "stages": ["summarize", "index"]})
    settings = get_settings().model_copy(update={"ops_run_stages": request})
    assert ops_run_stages(sessions, queue, settings) == f"1 of 2 stage(s) queued for {cid}"
    assert ops_run_stages(sessions, queue, settings) == "already done"
    with sessions() as db:
        pending = db.scalars(
            select(Job).where(Job.stage == "summarize", Job.status == JobStatus.PENDING)
        ).all()
        assert len(pending) == 1


def test_quiet_lines_are_measured_and_flagged_for_checking(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    """10.21: measure_levels stores each current line's level; the segments API
    flags lines below LOW_AUDIO_DBFS (-40) as low audio."""
    import io
    import wave

    import numpy as np

    from smriti_worker.levels import measure_levels

    cid = world["eko_meeting"]
    t = np.arange(16000 * 2) / 16000
    loud = (8000 * np.sin(2 * np.pi * 200 * t)).astype(np.int16)  # about -15 dBFS
    faint = (150 * np.sin(2 * np.pi * 200 * t)).astype(np.int16)  # about -50 dBFS
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.concatenate([loud, faint]).tobytes())
    with sessions.begin() as db:
        track = db.scalars(select(AudioTrack).where(AudioTrack.conversation_id == cid)).one()
        storage.save(track.storage_key, out.getvalue(), overwrite=True)
        raw = Transcript(conversation_id=cid, kind=TranscriptKind.RAW_ASR, provider="indic_worker")
        db.add(raw)
        db.flush()
        for start, text in ((0, "one"), (2000, "two")):
            db.add(
                TranscriptSegment(
                    conversation_id=cid,
                    transcript_id=raw.id,
                    source=TrackSource.MIC,
                    start_ms=start,
                    end_ms=start + 2000,
                    text=text,
                )
            )
    assert measure_levels(cid, sessions, storage) == 2
    assert measure_levels(cid, sessions, storage) == 0  # already measured
    lines = client.get(f"/conversations/{cid}/segments", headers=world["alice"].headers).json()
    flags = [
        (round(x["level_dbfs"]), x["low_audio"]) for x in sorted(lines, key=lambda x: x["start_ms"])
    ]
    assert flags[0][1] is False and flags[1][1] is True
    assert flags[0][0] > -16 and flags[1][0] < -45
    # 10.37: too quiet to trust (no recognizer confidence here): unclear, low audio.
    ordered = sorted(lines, key=lambda x: x["start_ms"])
    assert [(x["unclear"], x["unclear_reason"]) for x in ordered] == [
        (False, None),
        (True, "low_audio"),
    ]


def test_the_enhancement_trial_takes_numbers_only_and_never_ingests(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
    storage: LocalFileStorage,
) -> None:
    cid = world["eko_meeting"]
    queue.enqueue("transcribe_indic_eval", {"conversation_id": str(cid)})
    # The normal worker does not take it; only a claim for the trial does.
    assert client.post("/worker/transcription/claim", headers=bearer(TOKEN)).status_code == 204
    job = client.post(
        "/worker/transcription/claim",
        params={"stage": "transcribe_indic_eval"},
        headers=bearer(TOKEN),
    ).json()
    url = f"/worker/transcription/jobs/{job['job_id']}/evaluation"
    text = {
        "lease_token": job["lease_token"],
        "model": "m",
        "tracks": [{"plain": {"note": "words"}}],
    }
    assert client.post(url, json=text, headers=bearer(TOKEN)).status_code == 422
    numbers = {
        "source": "mic",
        "plain": {"words": 10, "repetition_share": 0.1},
        "agreement_between": 0.9,
    }
    body = {"lease_token": job["lease_token"], "model": "m", "tracks": [numbers]}
    assert client.post(url, json=body, headers=bearer(TOKEN)).status_code == 202
    with sessions() as db:
        assert db.get(Job, uuid.UUID(job["job_id"])).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]
        assert db.scalars(select(Job).where(Job.stage == "ingest_transcription")).all() == []
        assert db.scalars(select(Transcript).where(Transcript.conversation_id == cid)).all() == []


# --- audio added later (10.22) --------------------------------------------------------


def _wav(ms: int) -> bytes:
    import io
    import wave

    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16_000)
        w.writeframes(b"\x10\x00" * 16 * ms)
    return out.getvalue()


def test_audio_added_later_goes_to_the_worker_alone_and_is_shifted(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
) -> None:
    from smriti_worker.asr import AsrResult, AsrSegment
    from smriti_worker.transcribe import load_work, transcribe_conversation

    cid = world["eko_meeting"]
    first, later = _wav(10_000), _wav(4_000)
    with sessions.begin() as db:
        track = db.scalars(select(AudioTrack).where(AudioTrack.conversation_id == cid)).one()
        storage.save(track.storage_key, first, overwrite=True)

    class Earlier:
        model_name = "fake:test"

        def transcribe(self, audio: object) -> AsrResult:
            return AsrResult(
                "hi", None, 10_000, [AsrSegment(0, 9_000, "पहला हिस्सा", "hi", None, None)]
            )

    transcribe_conversation(cid, sessions, storage, Earlier(), queue)  # type: ignore[arg-type]
    with sessions.begin() as db:
        key = f"conversations/{cid}/audio/mic-part1.wav"
        storage.save(key, later)
        db.add(
            AudioTrack(
                conversation_id=cid,
                source=TrackSource.MIC,
                part=1,
                storage_key=key,
                content_type="audio/wav",
                size_bytes=len(later),
                sha256="1" * 64,
            )
        )
        db.get(Conversation, cid).recording_parts = 2  # type: ignore[union-attr]

    work = load_work(sessions, cid, None)
    assert work is not None and [t.part for t in work.tracks] == [1] and work.base_id is not None
    client.post("/worker/transcription/claim", headers=bearer(TOKEN))  # the worker is alive
    settings = chain_settings()
    plan = delegate(
        sessions, queue, settings, cid, list(settings.asr_chain), None, parts=[1], base=work.base_id
    )
    assert plan.delegated
    job = client.post("/worker/transcription/claim", headers=bearer(TOKEN)).json()
    # Only the new part is sent to the worker.
    assert [t["track_id"] for t in job["tracks"]] == [str(work.tracks[0].id)]
    body = result_body(job, str(work.tracks[0].id))
    body["tracks"][0]["segments"] = [
        {"start_ms": 500, "end_ms": 3_000, "text": "दूसरा", "speaker": 0}
    ]
    sent = client.post(f"/worker/transcription/jobs/{job['job_id']}/result", json=body,
                       headers=bearer(TOKEN))  # fmt: skip
    assert sent.status_code == 202, sent.text
    with sessions() as db:
        payload = db.scalars(select(Job.payload).where(Job.stage == "ingest_transcription")).one()
    assert payload["parts"] == [1] and payload["base"] == str(work.base_id)

    raw_id = ingest_transcription(
        cid, payload["result_key"], None, sessions, storage, queue, get_settings(),
        parts=payload["parts"], base_id=work.base_id,
    )  # fmt: skip
    assert raw_id is not None
    with sessions() as db:
        raw = db.get(Transcript, raw_id)
        assert raw is not None and raw.audio_parts == 2
        got = [(s.start_ms, s.end_ms, s.text) for s in db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == raw_id)
            .order_by(TranscriptSegment.start_ms))]  # fmt: skip
    # The earlier line kept; the new one moved after the first part's 10 s.
    assert got == [(0, 9_000, "पहला हिस्सा"), (10_500, 13_000, "दूसरा")]


# --- 10.61: no silent fallback, outage alerts, choosing a model ----------------------


@pytest.fixture
def chain_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The deployed chain with the default ASR_FALLBACK_MODE (wait)."""
    monkeypatch.setenv("ASR_PROVIDERS", "indic_worker,faster_whisper")
    monkeypatch.delenv("ASR_FALLBACK_MODE", raising=False)
    get_settings.cache_clear()


def test_a_meeting_waits_for_the_worker_and_a_person_may_choose_another_model(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
    chain_env: None,
) -> None:
    cid = world["eko_meeting"]
    settings = get_settings()
    assert settings.asr_fallback_mode == "wait"
    # The worker has never called in: the job still goes to it (no silent fallback).
    plan = delegate(sessions, queue, settings, cid, list(settings.asr_chain), None)
    assert plan.delegated and plan.attempts == []
    with sessions.begin() as db:
        db.execute(update(Job).where(Job.stage == REMOTE_STAGE).values(
            created_at=datetime.now(UTC) - timedelta(hours=2)))  # fmt: skip
        assert hand_over_stale(db, queue, settings) == 0
    with sessions() as db:
        remote = db.scalars(select(Job).where(Job.stage == REMOTE_STAGE)).one()
        assert remote.status == JobStatus.PENDING
        assert not db.scalars(select(Job).where(Job.stage == "transcribe")).all()
        assert not db.scalars(select(Notification).where(Notification.kind == "asr_fallback")).all()

    # The meeting page says so.
    alice, bob = world["alice"], world["bob"]
    transcribe = next(
        s
        for s in client.get(f"/conversations/{cid}/status", headers=alice.headers).json()["stages"]
        if s["stage"] == "transcribe"
    )
    assert (transcribe["state"], transcribe["waiting_for"]) == ("pending", "indic_worker")

    # What can run now, and why not.
    models = {
        m["provider"]: m
        for m in client.get(
            f"/conversations/{cid}/transcription/models", headers=alice.headers
        ).json()
    }
    assert models["indic_worker"]["default"] and not models["indic_worker"]["available"]
    assert models["indic_worker"]["reason"] == "The Indic worker is down"
    assert models["faster_whisper"]["available"]
    # A model that is not available is refused with its reason; nobody else may choose.
    url = f"/conversations/{cid}/transcription/use-model"
    r = client.post(url, json={"provider": "indic_worker"}, headers=alice.headers)
    assert (r.status_code, r.json()["detail"]) == (422, "The Indic worker is down")
    assert (
        client.post(url, json={"provider": "faster_whisper"}, headers=bob.headers).status_code
        == 404
    )

    # The owner chooses Whisper now: the waiting job is cancelled, one new job queued.
    r = client.post(url, json={"provider": "faster_whisper"}, headers=alice.headers)
    assert r.status_code == 200 and r.json()["cancelled_jobs"] == 1
    with sessions() as db:
        remote = db.scalars(select(Job).where(Job.stage == REMOTE_STAGE)).one()
        assert (remote.status, remote.cancelled_by) == (JobStatus.CANCELLED, alice.id)
        chosen = db.scalars(select(Job).where(Job.stage == "transcribe")).one()
        assert chosen.payload["providers"] == ["faster_whisper"]
        audit = db.scalars(select(AuditLog).where(AuditLog.resource_id == str(chosen.id))).one()
        assert audit.details["provider"] == "faster_whisper" and audit.details["chosen"]
    # A second click is not a second job.
    assert (
        client.post(url, json={"provider": "faster_whisper"}, headers=alice.headers).status_code
        == 409
    )


def test_a_failure_reported_by_the_worker_is_not_handed_over_on_its_own(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
    chain_env: None,
) -> None:
    cid = world["eko_meeting"]
    client.post("/worker/transcription/claim", headers=bearer(TOKEN))
    settings = get_settings()
    assert delegate(sessions, queue, settings, cid, list(settings.asr_chain), None).delegated
    job = client.post("/worker/transcription/claim", headers=bearer(TOKEN)).json()
    r = client.post(
        f"/worker/transcription/jobs/{job['job_id']}/fail",
        json={"lease_token": job["lease_token"], "error": "RuntimeError", "retryable": False},
        headers=bearer(TOKEN),
    )
    assert r.json()["status"] == "failed"
    with sessions() as db:
        assert not db.scalars(select(Job).where(Job.stage == "transcribe")).all()
    transcribe = next(
        s
        for s in client.get(f"/conversations/{cid}/status", headers=world["alice"].headers).json()[
            "stages"
        ]
        if s["stage"] == "transcribe"
    )
    assert transcribe["state"] == "failed"


def test_an_outage_alerts_admins_once_and_says_when_it_is_back(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    chain_env: None,
) -> None:
    from smriti_backend.remote_asr.health import TranscriptionWorkerOutage, check_workers

    settings = get_settings()
    root, alice, acme_admin = world["root"], world["alice"], world["acme_admin"]
    client.post("/worker/transcription/claim", headers=bearer(TOKEN))
    client.post("/worker/transcription/claim", headers=bearer(ACME_TOKEN))
    assert client.get("/transcription/health", headers=alice.headers).json()["indic_worker"] == "up"
    with sessions.begin() as db:
        assert check_workers(db, settings) == []
        # Eko's worker went quiet 10 minutes ago (Acme's still calls in).
        quiet = datetime.now(UTC) - timedelta(minutes=10)
        db.execute(update(ServiceToken).where(ServiceToken.organization_id != world["acme"])
                   .values(last_seen_at=quiet))  # fmt: skip
        assert check_workers(db, settings) == ["down"]
        assert check_workers(db, settings) == []  # once per outage
    health = client.get("/transcription/health", headers=alice.headers).json()
    assert health["indic_worker"] == "down" and health["down_since"]
    assert (
        client.get("/transcription/health", headers=acme_admin.headers).json()["indic_worker"]
        == "up"
    )
    with sessions() as db:
        down = db.scalars(
            select(Notification).where(Notification.kind == "indic_worker_down")
        ).all()
        assert {n.user_id for n in down} == {root.id}  # Eko's admins only
        assert db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "transcription_worker")
        ).one()

    # A meeting transcribed by Whisper meanwhile is counted when it comes back.
    with sessions.begin() as db:
        db.add(
            Transcript(
                conversation_id=world["eko_meeting"],
                kind=TranscriptKind.RAW_ASR,
                provider="faster_whisper",
                fallback_reason="worker_down",
            )
        )
    client.post("/worker/transcription/claim", headers=bearer(TOKEN))
    with sessions.begin() as db:
        assert check_workers(db, settings) == ["back"]
        outage = db.scalars(select(TranscriptionWorkerOutage)).one()
        assert outage.ended_at is not None and outage.other_model_meetings == 1
        back = db.scalars(
            select(Notification).where(Notification.kind == "indic_worker_back")
        ).one()
        assert back.payload["minutes"] >= 10 and back.payload["other_model_meetings"] == 1
    assert client.get("/transcription/health", headers=alice.headers).json()["indic_worker"] == "up"

    # The start-up list names the meeting with counts only.
    from smriti_backend.ops.asr_fallbacks import fallback_meetings

    with sessions() as db:
        rows = fallback_meetings(db)
    assert [(r["conversation_id"], r["reason"], r["edited"]) for r in rows] == [
        (str(world["eko_meeting"]), "worker_down", False)
    ]
    assert "Weekly sync" not in json.dumps(rows)


def test_the_one_time_action_reruns_unedited_fallback_meetings_only(
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
) -> None:
    from smriti_backend.speaker_id.models import SpeakerEdit, SpeakerEditKind

    untouched = meeting(sessions, storage, world["alice"].id, "Fallback A")
    edited = meeting(sessions, storage, world["alice"].id, "Fallback B")
    with sessions.begin() as db:
        for cid in (untouched, edited):
            db.add(
                Transcript(
                    conversation_id=cid,
                    kind=TranscriptKind.RAW_ASR,
                    provider="faster_whisper",
                    fallback_reason="worker_down",
                )
            )
        db.flush()
        raw_b = db.scalars(
            select(Transcript.id).where(Transcript.conversation_id == edited)
        ).first()
        db.add(
            SpeakerEdit(
                transcript_id=raw_b,
                conversation_id=edited,
                speaker_label="Speaker 1",
                kind=SpeakerEditKind.UNKNOWN,
                edited_by=world["alice"].id,
            )
        )
    request = json.dumps({"fallbacks": True, "providers": ["indic_worker"]})
    settings = get_settings().model_copy(
        update={"ops_retranscribe": request, "asr_providers": ("indic_worker", "faster_whisper")}
    )
    outcome = json.loads(ops_retranscribe(sessions, queue, settings))
    assert outcome == {
        "fallback_meetings": 2,
        "queued": [str(untouched)],
        "skipped": [str(edited)],
    }
    with sessions() as db:
        [job] = db.scalars(select(Job).where(Job.stage == "transcribe")).all()
        assert job.payload["conversation_id"] == str(untouched)
        assert job.payload["providers"] == ["indic_worker"] and job.payload["replaces"]
    assert ops_retranscribe(sessions, queue, settings) == "already done"
