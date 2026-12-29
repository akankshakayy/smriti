"""Voice matching diagnosis (plan 10.59): voiceprint sanity, labelled trials from the
answer key, scoring variants, and the best one matched again as ANOTHER speaker version
(the earlier version, speaker names and suggestions untouched); numbers only in the
logs; once per meeting. Matching uses the enrollment part of a voiceprint unless
SPEAKER_MATCH_USE_LEARNED. Synthetic tones stand in for voices.

10.60: the app plans (times only) and scores; the R730 host's work (embedding with
every model) is played here in-process by `voice_host.run_in_process`. No model and no
audio is loaded by the app's plan or score."""

import base64
import io
import logging
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.answer_key.models import AnswerKeyVersion
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    SpeakerName,
    TrackSource,
)
from smriti_backend.jobs import Job, PostgresJobQueue
from smriti_backend.metrics.models import EvalRun
from smriti_backend.ops.voice_check import queue_voice_diag
from smriti_backend.orgs.models import Organization
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.matching import print_column
from smriti_backend.speaker_id.models import SpeakerSuggestion, VoiceProfile
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.storage import LocalFileStorage
from smriti_worker import voice_clips, voice_diag, voice_eval, voice_host

from .conftest import MakeActor

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes(range(32))).decode()
RATE = 16_000
VOICES = {200: [1.0, 0.0, 0.0, 0.0], 400: [0.0, 1.0, 0.0, 0.0], 700: [0.0, 0.0, 1.0, 0.0]}
PRODUCTION = "sherpa-onnx:wespeaker_en_voxceleb_resnet34_LM_norm"


class ToneEmbedder:
    """Stands in for a speaker-embedding model: the loudest tone's voice, plus a little
    noise so same-person scores are high but not identical."""

    def __init__(self, seed: int) -> None:
        self.rng = np.random.default_rng(seed)
        self.seconds_in = self.seconds_spent = 0.0

    def embed(self, pcm: np.ndarray | None) -> np.ndarray | None:
        if pcm is None or not len(pcm):
            return None
        self.seconds_in += len(pcm) / RATE
        spectrum = np.abs(np.fft.rfft(pcm.astype("float32")))
        freq = float(np.argmax(spectrum)) * RATE / len(pcm)
        v = np.asarray(VOICES[min(VOICES, key=lambda f: abs(f - freq))]) + self.rng.normal(
            0, 0.05, 4
        )
        return v / np.linalg.norm(v)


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


EMBED_KEY = base64.b64encode(bytes(range(32, 64))).decode()
COHORT = np.random.default_rng(7).normal(size=(12, 4))
COHORT[:, :3] *= 0.2  # public voices: none of the meeting's
COHORT /= np.linalg.norm(COHORT, axis=1, keepdims=True)


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICEPRINT_KEY", KEY)
    monkeypatch.setenv("VOICE_EMBED_KEY", EMBED_KEY)
    monkeypatch.setenv("SPEAKER_MATCH_MIN_SPEECH", "5")
    get_settings.cache_clear()
    # Short blocks and trials for a two-minute recording.
    monkeypatch.setattr(voice_diag, "BLOCK_MS", 20_000)
    monkeypatch.setattr(voice_diag, "TRIAL_SECONDS", 5.0)
    monkeypatch.setattr(voice_diag, "MIN_TRIAL_SECONDS", 4.0)
    monkeypatch.setattr(voice_diag, "MIN_TARGET_TRIALS", 2)

    # The app never loads a model or computes a cohort (10.60): only the host does.
    def no_model(*_a: object, **_k: object) -> None:
        raise AssertionError("a voice model was loaded in the app")

    monkeypatch.setattr(voice_eval, "Embedder", no_model)
    monkeypatch.setattr(voice_eval, "public_cohort", no_model)


def host(sessions: sessionmaker[Session], world: dict[str, Any]) -> str | None:
    """The R730 runner's work, in this process."""
    return voice_host.run_in_process(
        sessions,
        world["store"],
        get_settings(),
        world["queue"],
        lambda name: ToneEmbedder(len(name)),
        lambda name: COHORT,
    )


def diagnose(
    sessions: sessionmaker[Session], world: dict[str, Any], models: tuple[str, ...]
) -> dict[str, Any]:
    out = voice_diag.plan(
        sessions, world["store"], get_settings(), "2/12/26", models=models, queue=world["queue"]
    )
    assert out["status"].startswith("queued"), out
    score_job = host(sessions, world)
    assert score_job is not None
    with sessions() as db:
        embed_id = db.get(Job, uuid.UUID(score_job)).payload["embed_job_id"]
    return voice_clips.score_job(sessions, world["store"], get_settings(), embed_id)


def _profile(
    user_id: uuid.UUID, voice: list[float], anchor: list[float] | None = None
) -> VoiceProfile:
    s = get_settings()
    return VoiceProfile(
        user_id=user_id,
        embedding_encrypted=crypto.encrypt_vector(voice, user_id, s),
        anchor_encrypted=crypto.encrypt_vector(anchor, user_id, s) if anchor else None,
        learned_weight=10.0 if anchor else 0.0,
        learned_max_weight=10.0 if anchor else 0.0,
        model=PRODUCTION,
        dimension=4,
        samples=1,
        enrolled_seconds=40.0,
        consent_version="test",
        consent_at=datetime.now(UTC),
    )


@pytest.fixture
def world(
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> dict[str, Any]:
    store = LocalFileStorage(tmp_path / "storage")
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    owner, asha, ravi = (make_actor(n) for n in ("owner", "asha", "ravi"))
    with sessions.begin() as db:
        c = Conversation(
            title="2/12/26",
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )
        db.add(c)
        db.flush()
        key = f"conversations/{c.id}/audio/mic.wav"
        # 0-80 s Asha (200 Hz), 80-120 s a guest nobody enrolled (700 Hz).
        store.save(key, wav([(200, 80.0), (700, 40.0)]))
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
                conversation_id=c.id, speaker_label="Voice 9", user_id=owner.id, display_name="o"
            )
        )
        # Asha's print learned something wrong (towards Ravi); her enrollment is right.
        db.add(_profile(asha.id, [0.6, 0.8, 0.0, 0.0], anchor=VOICES[200]))
        db.add(_profile(ravi.id, VOICES[400]))
        db.add(
            AnswerKeyVersion(
                conversation_id=c.id,
                number=1,
                source="editor",
                lines=[
                    {
                        "id": "a",
                        "source": "mic",
                        "start_ms": 0,
                        "end_ms": 80_000,
                        "speaker": {"kind": "person", "user_id": str(asha.id)},
                    },
                    {
                        "id": "b",
                        "source": "mic",
                        "start_ms": 80_000,
                        "end_ms": 120_000,
                        "speaker": {"kind": "guest", "guest": 1},
                    },
                ],  # fmt: skip
                labelled=[[0, 120_000]],
                created_by=owner.id,
            )
        )
        turns = f"conversations/{c.id}/speaker_versions/base.json"
        store.save(
            turns,
            b'{"model": "m", "turns": ['
            b'{"source": "mic", "start_ms": 0, "end_ms": 80000, "label": "Voice 1"},'
            b'{"source": "mic", "start_ms": 80000, "end_ms": 120000, "label": "Voice 2"}]}',
        )
        base = SpeakerVersion(
            conversation_id=c.id,
            model="pyannote/speaker-diarization-community-1",
            status="ready",
            turns_key=turns,
            speakers=[{"label": "Voice 1", "sureness": "could_be_a_or_b"}],
            summary={"voices_found": 2, "turns": 2},
            finished_at=datetime.now(UTC),
        )
        db.add(base)
        db.flush()
        cid, base_id = c.id, base.id
    return {"cid": cid, "base": base_id, "asha": asha, "ravi": ravi, "store": store, "queue": queue}


def test_matching_uses_the_enrollment_part_unless_told(
    sessions: sessionmaker[Session], world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asha = world["asha"].id
    with sessions() as db:
        blob = db.scalar(select(print_column(get_settings())).where(VoiceProfile.user_id == asha))
        assert crypto.decrypt_vector(blob, asha, get_settings()) == pytest.approx(VOICES[200])
        # A voiceprint that never learned has no anchor: its embedding is the enrollment.
        ravi = world["ravi"].id
        blob = db.scalar(select(print_column(get_settings())).where(VoiceProfile.user_id == ravi))
        assert crypto.decrypt_vector(blob, ravi, get_settings()) == pytest.approx(VOICES[400])
    monkeypatch.setenv("SPEAKER_MATCH_USE_LEARNED", "true")
    get_settings.cache_clear()
    with sessions() as db:
        blob = db.scalar(select(print_column(get_settings())).where(VoiceProfile.user_id == asha))
        assert crypto.decrypt_vector(blob, asha, get_settings()) == pytest.approx(
            [0.6, 0.8, 0.0, 0.0]
        )


def test_diagnosis_end_to_end(
    sessions: sessionmaker[Session], world: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    cid, queue = world["cid"], world["queue"]
    with sessions.begin() as db:
        org = db.scalars(select(Organization.id).where(Organization.is_operator.is_(True))).one()
        assert queue_voice_diag(db, queue, org, "2/12/26") == {"status": "queued"}
    with sessions.begin() as db:
        assert queue_voice_diag(db, queue, org, "2/12/26") == {"status": "already queued"}

    caplog.set_level(logging.INFO, logger="smriti_worker.voice_diag")
    summary = diagnose(sessions, world, ("other_model",))
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("VOICE DIAG")]
    sections = {line.split(" ")[2] for line in lines}
    assert {"QUEUED", "PRINTS", "TRUTH", "VARIANT", "MODEL", "SUMMARY", "NEW", "DONE"} <= sections
    # Numbers only: no user ids, meeting ids or titles in the log.
    text = "\n".join(lines)
    for secret in (str(world["asha"].id), str(world["ravi"].id), str(cid), "2/12/26"):
        assert secret not in text

    prints = next(x for x in lines if x.startswith("VOICE DIAG PRINTS"))
    assert '"learned_people":1' in prints and '"people":2' in prints
    # The new version's voiceprints never come from the target meeting itself.
    assert "|room|" not in summary["chosen"]["variant"]
    assert "|enrollment+room|" not in summary["chosen"]["variant"]

    with sessions() as db:
        versions = db.scalars(
            select(SpeakerVersion)
            .where(SpeakerVersion.conversation_id == cid)
            .order_by(SpeakerVersion.created_at)
        ).all()
        assert len(versions) == 2
        old, new = versions
        assert old.id == world["base"] and old.speakers[0]["sureness"] == "could_be_a_or_b"
        assert (
            new.status == "ready" and new.summary["method"]["name"] == summary["chosen"]["variant"]
        )
        assert new.summary["based_on"] == str(old.id) and new.turns_key == old.turns_key
        voices = {s["label"]: s for s in new.speakers}
        assert voices["Voice 1"]["user_id"] == str(world["asha"].id)
        assert voices["Voice 2"]["user_id"] is None  # the guest is never named
        # Nothing current written.
        assert db.scalar(select(func.count()).select_from(SpeakerSuggestion)) == 0
        assert db.scalar(select(func.count()).select_from(SpeakerName)) == 1

    # Once per meeting: nothing more is queued for the host.
    assert voice_diag.plan(
        sessions, world["store"], get_settings(), "2/12/26", models=(), queue=queue
    ) == {"status": "already made"}
    with sessions() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(SpeakerVersion)
                .where(SpeakerVersion.conversation_id == cid)
            )
            == 2
        )
    with sessions.begin() as db:
        assert queue_voice_diag(db, queue, org, "2/12/26") == {"status": "already made"}


def test_numbers_stored_with_each_models_host_memory(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    """Every model's numbers, including its peak memory measured on the host, are kept
    as an eval_runs row (the server log keeps only 2,000 lines); no ids or titles."""
    summary = diagnose(sessions, world, ("other_model", "third"))
    with sessions() as db:
        row = db.scalars(select(EvalRun).where(EvalRun.suite == "voice_diagnosis")).one()
    assert row.totals["variants"] == summary["variants"]
    assert row.totals["chosen.made_version"] == 1.0
    assert row.totals["chosen.crossfit.coverage"] == summary["chosen"]["crossfit"]["coverage"]
    for model in ("other_model", "third", get_settings().diarization_embedding_model.stem):
        assert row.totals[f"model.{model}.peak_mb"] == 1.0
    text = repr(row.totals) + repr(row.model) + repr(row.samples)
    for secret in (str(world["asha"].id), str(world["ravi"].id), str(world["cid"]), "2/12/26"):
        assert secret not in text


def test_measure_and_choose() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    scored = [(f"u:{a}", {a: 0.9, b: 0.5})] * 6 + [("n:g1", {a: 0.4, b: 0.3})] * 4
    m = voice_diag.measure(scored, normalized=False, target_rate=0.02)
    assert m["top1"] == 1.0 and m["eer"] == 0.0
    assert m["fit"]["wrong"] == 0 and m["crossfit"]["coverage"] == 1.0
    assert m["at_0_65_0_1"] == {"named": 6, "wrong": 0, "coverage": 1.0}
    base = {"uses_target": False, "target_rate": 0.02, "all": m, "target": m}
    worse = {**base, "all": {**m, "eer": 0.3}, "target": {**m, "eer": 0.3}}
    leaky = {**base, "uses_target": True}
    assert voice_diag.choose([worse, base, leaky], has_target_trials=True) is base
    assert voice_diag.spread([]) == {"n": 0}
