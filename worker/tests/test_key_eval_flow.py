"""Learning from an answer key (10.56), end to end on synthetic tones: an enrolled
person's voiceprint learns and can be rolled back; a guest never gets a voiceprint; an
update that raises held-out wrong names is not applied. Scoring stores numbers only."""

import io
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.answer_key.models import AnswerKeyScore, AnswerKeyVersion
from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.settings import Settings, get_settings
from smriti_backend.speaker_id import crypto, learning
from smriti_backend.speaker_id.models import VoiceProfile, VoiceProfileUpdate, VoiceProfileVersion
from smriti_backend.storage import LocalFileStorage
from smriti_worker import key_eval, voice_eval

pytestmark = pytest.mark.integration

RATE = 16_000
KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
TONES = {200: [1.0, 0.0, 0.0], 300: [0.6, 0.8, 0.0], 350: [0.49, 0.8717, 0.0], 400: [0.0, 1.0, 0.0]}
BLOCK = 10_000


class ToneEmbedder:
    def __init__(self, *args: object) -> None:
        pass

    def embed(self, pcm: np.ndarray | None) -> np.ndarray | None:
        if pcm is None or len(pcm) < RATE // 2:
            return None
        spectrum = np.abs(np.fft.rfft(pcm.astype("float32")))
        freq = float(np.argmax(spectrum)) * RATE / len(pcm)
        v = np.asarray(TONES[min(TONES, key=lambda f: abs(f - freq))])
        return v / np.linalg.norm(v)


def wav(tones: list[int]) -> bytes:
    """One tone per 10 s block."""
    t = np.arange(BLOCK * RATE // 1000) / RATE
    pcm = np.concatenate([(8000 * np.sin(2 * np.pi * f * t)).astype(np.int16) for f in tones])
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return out.getvalue()


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    monkeypatch.setenv("VOICEPRINT_KEY", KEY)
    monkeypatch.setenv("SPEAKER_MATCH_THRESHOLD", "0.5")
    monkeypatch.setenv("SPEAKER_MATCH_MIN_SPEECH", "5")
    get_settings.cache_clear()
    monkeypatch.setattr(key_eval, "BLOCK_MS", BLOCK)
    monkeypatch.setattr(voice_eval, "Embedder", ToneEmbedder)
    return get_settings()


def build(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    settings: Settings,
    tones: list[int],
    people: list[str],
) -> tuple[uuid.UUID, uuid.UUID]:
    """A meeting whose 10 s blocks are `tones`, labelled `people` ("A" enrolled, "g1" a
    guest); A's voiceprint is tone 200."""
    model = f"sherpa-onnx:{settings.diarization_embedding_model.stem}"
    with sessions.begin() as db:
        a = create_local_user(db, username=f"a{uuid.uuid4().hex[:6]}", password="x" * 12)
        c = Conversation(
            title="T",
            owner_id=a.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )
        db.add(c)
        db.flush()
        key = f"conversations/{c.id}/audio/mic.wav"
        storage.save(key, wav(tones))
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
        t = Transcript(conversation_id=c.id, kind=TranscriptKind.DIARIZED)
        db.add(t)
        db.flush()
        lines = []
        for i, who in enumerate(people):
            db.add(
                TranscriptSegment(
                    conversation_id=c.id,
                    transcript_id=t.id,
                    source=TrackSource.MIC,
                    speaker_label=f"Speaker {who}",
                    start_ms=i * BLOCK,
                    end_ms=(i + 1) * BLOCK,
                    text="x",
                )
            )
            sp = (
                {"kind": "person", "user_id": str(a.id)}
                if who == "A"
                else {"kind": "guest", "guest": int(who[1:])}
            )
            lines.append(
                {
                    "id": str(i),
                    "source": "mic",
                    "start_ms": i * BLOCK,
                    "end_ms": (i + 1) * BLOCK,
                    "speaker": sp,
                    "text": "",
                }
            )
        db.add(
            AnswerKeyVersion(
                conversation_id=c.id,
                number=1,
                source="editor",
                lines=lines,
                labelled=[[0, len(people) * BLOCK]],
                created_by=a.id,
            )
        )
        profile = VoiceProfile(
            user_id=a.id,
            embedding_encrypted=crypto.encrypt_vector(TONES[200], a.id, settings),
            model=model,
            dimension=3,
            samples=1,
            enrolled_seconds=30.0,
            consent_version="test",
            consent_at=datetime.now(UTC),
        )
        db.add(profile)
        learning.record_version(db, profile, learning.VoiceChange.ENROLLED, a.id, first=True)
        return c.id, a.id


def test_learns_enrolled_never_guests_and_rolls_back(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    storage = LocalFileStorage(tmp_path / "s")
    # teach A | held-out guest | teach A | held-out A
    cid, a = build(sessions, storage, setup, [200, 400, 200, 200], ["A", "g1", "A", "A"])
    result = key_eval.learn(sessions, storage, setup, cid, None, str(a))
    assert result is not None and result["applied"] == 1, result
    assert result["held_out_after"]["wrong"] == 0 and result["held_out_people"] == 2
    with sessions.begin() as db:
        assert db.scalar(select(VoiceProfile.user_id).where(VoiceProfile.user_id != a)) is None
        profile = db.get(VoiceProfile, a)
        assert profile is not None and profile.version == 2 and profile.samples == 2
        update = db.scalars(select(VoiceProfileUpdate).where(VoiceProfileUpdate.user_id == a)).one()
        assert update.applied and update.speaker_label == "answer key v1"
        learning.rollback(db, profile, 1, a)
        assert profile.version == 3
        versions = db.scalars(
            select(VoiceProfileVersion.change).where(VoiceProfileVersion.user_id == a)
        ).all()
        assert sorted(versions) == ["enrolled", "learned", "rolled_back"]
        assert db.scalars(select(AnswerKeyScore.kind)).all() == ["learning"]
    # Once per key: the same key does not teach twice.
    again = key_eval.learn(sessions, storage, setup, cid, None, str(a))
    assert again is not None and again["applied"] == 0
    assert again["skipped"] == {"already_learned": 1}


def test_an_update_that_raises_held_out_wrong_names_is_not_applied(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    storage = LocalFileStorage(tmp_path / "s")
    # A's labelled speech (tone 300) would pull the voiceprint towards the guest (350).
    cid, a = build(sessions, storage, setup, [300, 350, 300], ["A", "g1", "A"])
    result = key_eval.learn(sessions, storage, setup, cid, None, str(a))
    assert result is not None and result["applied"] == 0, result
    assert result["skipped"] == {"held_out_worse": 1}
    assert result["held_out_before"]["wrong"] == 0
    with sessions() as db:
        profile = db.get(VoiceProfile, a)
        assert profile is not None and profile.version == 1
        update = db.scalars(select(VoiceProfileUpdate)).one()
        assert not update.applied and update.reason == "held_out_worse"


def test_separation_scores_the_diarizer_on_the_key(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    storage = LocalFileStorage(tmp_path / "s")
    cid, a = build(sessions, storage, setup, [200, 400, 200], ["A", "g1", "A"])
    result = key_eval.separation(sessions, cid, None, str(a))
    assert result is not None
    assert result["people"] == 2 and result["speakers"] == 2 and result["count_error"] == 0
    assert result["error_rate"] == 0.0 and result["labelled_seconds"] == 30.0
    with sessions() as db:
        stored = db.scalars(select(AnswerKeyScore)).one()
        assert stored.kind == "separation" and "text" not in stored.result


def test_matching_counts_correct_and_never_names_the_guest(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    storage = LocalFileStorage(tmp_path / "s")
    cid, a = build(sessions, storage, setup, [200, 400, 200, 400], ["A", "g1", "A", "g1"])
    result = key_eval.matching(sessions, storage, setup, cid, None, str(a))
    assert result is not None, result
    assert result["speakers"] == 2 and result["correct"] == 1, result
    assert result["wrong_names"] == 0 and result["wrong_names_to_guests"] == 0
    assert result["enrolled_speakers"] == 1 and result["not_enrolled_speakers"] == 1


def test_speaker_versions_get_the_same_separation_numbers(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    """10.70: a new speaker version is scored like the current speakers, on the same key,
    and once it is ready the scoring queues itself (once per key and version)."""
    import json

    from smriti_backend.jobs import Job, PostgresJobQueue
    from smriti_backend.speaker_versions.models import SpeakerVersion
    from smriti_backend.speaker_versions.service import score_version

    storage = LocalFileStorage(tmp_path / "s")
    cid, _ = build(sessions, storage, setup, [200, 400, 200], ["A", "g1", "A"])
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=1)
    ids = {}
    with sessions.begin() as db:
        for name, labels in (("one", ["V1", "V1", "V1"]), ("right", ["V1", "V2", "V1"])):
            v = SpeakerVersion(conversation_id=cid, model="m", status="ready", speakers=[])
            db.add(v)
            db.flush()
            v.turns_key = f"conversations/{cid}/speaker_versions/{v.id}.json"
            turns = [
                {"source": "mic", "start_ms": i * BLOCK, "end_ms": (i + 1) * BLOCK, "label": x}
                for i, x in enumerate(labels)
            ]
            storage.save(v.turns_key, json.dumps({"turns": turns}).encode())
            ids[str(v.id)] = name
        assert score_version(db, queue, v.id)
        db.flush()
        assert not score_version(db, queue, v.id)  # one is already waiting
    results = key_eval.speaker_versions(sessions, storage, cid, None)
    by = {ids[r["version_id"]]: r["separation"] for r in results}
    assert by["one"]["count_error"] == -1 and by["one"]["confusion"] > 0.3
    assert by["right"]["count_error"] == 0 and by["right"]["error_rate"] == 0.0
    with sessions.begin() as db:
        for job in db.scalars(select(Job)):
            db.delete(job)
        db.flush()
        assert not score_version(db, queue, v.id)  # scored for this key already
        assert len(db.scalars(select(AnswerKeyVersion)).all()) == 1  # labels untouched


def test_speaker_count_report_and_key_blocks(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    from sqlalchemy import update

    from smriti_backend.conversations.models import TranscriptSegment
    from smriti_backend.ops.speaker_count import key_blocks, meeting_count

    storage = LocalFileStorage(tmp_path / "s")
    cid, _ = build(sessions, storage, setup, [200, 400, 200], ["A", "g1", "A"])
    with sessions.begin() as db:
        c = db.get(Conversation, cid)
        assert c is not None
        row = meeting_count(db, c)
        assert row is not None and row["speakers"] == 2 and row["key_people"] == 2
        assert row["too_few"] is False
        db.execute(update(TranscriptSegment).values(speaker_label="Speaker 1"))
        row = meeting_count(db, c)
        assert row is not None and row["speakers"] == 1 and row["too_few"] is True
        assert "T" not in row.values()  # ids and numbers, no title
        blocks = key_blocks(db, storage, cid)
    assert blocks["labelled"] == [(0, 3 * BLOCK)]
    assert blocks["people"] == {
        "P1": {"seconds": 20, "guest": False},
        "P2": {"seconds": 10, "guest": True},
    }
    assert blocks["blocks"][0]["use"] == "teach" and blocks["blocks"][0]["labelled_s"] == 30


def test_voiceprints_are_checked_before_and_after_learning(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    """10.71: learning queues the check once; it matches the labelled blocks and another
    meeting where the person was confirmed and which taught nobody."""
    from sqlalchemy import delete

    from smriti_backend.answer_key import runs
    from smriti_backend.conversations.models import SpeakerName
    from smriti_backend.jobs import Job, PostgresJobQueue
    from smriti_worker import voiceprint_check

    storage = LocalFileStorage(tmp_path / "s")
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=1)
    cid, a = build(sessions, storage, setup, [200, 400, 200, 200], ["A", "g1", "A", "A"])
    other, twin = build(sessions, storage, setup, [200, 400, 200], ["A", "g1", "A"])
    with sessions.begin() as db:
        db.execute(delete(VoiceProfile).where(VoiceProfile.user_id == twin))
        db.add(SpeakerName(conversation_id=other, speaker_label="Speaker A", user_id=a,
                           display_name="x", set_by=a))  # fmt: skip
        db.add(SpeakerName(conversation_id=other, speaker_label="Speaker g1",
                           display_name="y", set_by=a))  # fmt: skip
    payload = {"conversation_id": str(cid), "key_number": 1, "requested_by": str(a)}
    key_eval.handle_learning(payload, sessions, storage, setup, queue)
    key_eval.handle_learning(payload, sessions, storage, setup, queue)  # taught already
    with sessions() as db:
        jobs = db.scalars(select(Job).where(Job.stage == runs.CHECK)).all()
        assert len(jobs) == 1 and runs.busy(db, cid)
        check = dict(jobs[0].payload)
    result = voiceprint_check.handle(check, sessions, storage, setup)
    assert result is not None and result["people_taught"] == 1
    assert result["production_uses"] == "enrolled"
    assert [b["taught"] for b in result["blocks"]] == [True, False, True, False]
    held_out = result["blocks"][3]["results"]["no_attendees"]
    assert held_out["before"]["trials"]["correct"] == 1 == held_out["after"]["trials"]["correct"]
    guest = result["blocks"][1]["results"]["attendees"]["after"]["trials"]
    assert guest["wrong"] == 0 and guest["unknown"] == 1
    [m] = result["meetings"]
    assert m["used_for_learning"] is False and m["speakers"] == 2
    assert m["results"]["attendees"]["after"]["speakers"]["correct"] == 1
    assert m["results"]["attendees"]["after"]["speakers"]["wrong"] == 0
    assert str(a) not in str(result)  # numbers only
    with sessions() as db:
        kinds = db.scalars(select(AnswerKeyScore.kind)).all()
        assert kinds.count("voiceprints") == 1


def test_a_trial_is_right_wrong_unsure_or_unknown() -> None:
    from smriti_worker.voiceprint_check import classify

    a, b = uuid.uuid4(), uuid.uuid4()
    assert classify({a: 0.8, b: 0.5}, f"u:{a}", 0.65, 0.1) == "correct"
    assert classify({a: 0.8, b: 0.5}, "n:g1", 0.65, 0.1) == "wrong"
    assert classify({a: 0.8, b: 0.75}, f"u:{a}", 0.65, 0.1) == "could_be_a_or_b"
    assert classify({a: 0.6, b: 0.2}, f"u:{a}", 0.65, 0.1) == "unknown"
    assert classify({}, f"u:{a}", 0.65, 0.1) == "unknown"


def test_audio_facts_name_nobody_and_find_missed_speech(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    """10.72: how it was recorded, and per person how loud and how much was missed."""
    from sqlalchemy import delete

    from smriti_worker.key_audio import audio

    storage = LocalFileStorage(tmp_path / "s")
    cid, a = build(sessions, storage, setup, [200, 400, 200], ["A", "g1", "A"])
    with sessions.begin() as db:
        db.execute(delete(TranscriptSegment).where(TranscriptSegment.speaker_label == "Speaker g1"))
    result = audio(sessions, storage, setup, cid, None, None)
    assert result is not None and str(a) not in str(result)
    [track] = result["recording"]
    assert track["container"] == "wav" and track["sample_rate"] == RATE and track["channels"] == 1
    people = {p["person"]: p for b in result["blocks"] for p in b["people"]}
    assert people["P1"]["missed_seconds"] == 0 and people["P2"]["missed_seconds"] == 10.0
    assert abs(people["P1"]["level_dbfs"] + 15.3) < 0.5


def test_a_key_makes_a_voiceprint_of_the_new_voice_model(
    sessions: sessionmaker[Session], tmp_path: Path, setup: Settings
) -> None:
    """10.73: someone whose voiceprint is of an older model gets a new one from the
    key's teaching blocks, checked on the held-out ones; before it, nobody was named."""
    from smriti_worker import voiceprint_check

    storage = LocalFileStorage(tmp_path / "s")
    cid, a = build(sessions, storage, setup, [200, 200, 400, 400], ["A", "A", "g1", "g1"])
    with sessions.begin() as db:
        db.get(VoiceProfile, a).model = "sherpa-onnx:old"  # type: ignore[union-attr]
        for v in db.scalars(select(VoiceProfileVersion)):
            v.model = "sherpa-onnx:old"
    result = key_eval.learn(sessions, storage, setup, cid, None)
    assert result is not None and (result["applied"], result["rebuilt"]) == (1, 1)
    assert result["held_out_before"]["named"] == 0
    assert (result["held_out_after"]["correct"], result["held_out_after"]["wrong"]) == (1, 0)
    with sessions() as db:
        profile = db.get(VoiceProfile, a)
        assert profile is not None and profile.model == setup.voice_model_name
        assert learning.meetings_only(profile)
        org = profile.organization_id
        sets, taught = voiceprint_check.print_sets(
            db, setup, org, setup.voice_model_name, cid, f"answer key v{result['key_number']}"
        )
    assert taught == [a] and a not in sets["before"] and a in sets["after"]


def test_blocks_are_cut_from_the_labelled_stretches() -> None:
    span = key_eval.Span("mic", 0, 400_000, "guest", "n:g1")
    blocks = key_eval.key_blocks([span], [[0, 450_000]])
    assert [(lo, hi, len(s)) for lo, hi, s in blocks] == [(0, 300_000, 1), (300_000, 450_000, 1)]
    assert blocks[1][2][0].end_ms == 400_000
