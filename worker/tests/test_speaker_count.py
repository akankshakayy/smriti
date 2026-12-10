"""Speaker count (plan 10.20), with fakes and synthetic audio bytes: the number of
speakers is a target for diarization (raised to it, never capped), the attendees are
the default hint, an online meeting's system track holds everyone but "Me", and
Re-identify diarizes the current raw version again with N as the target (never a
cap) as a new version, once, keeping the speakers people decided (10.53)."""

import uuid
from typing import Any, BinaryIO

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import (
    Conversation,
    SpeakerName,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import PostgresJobQueue
from smriti_backend.speaker_id.models import MeetingAttendee
from smriti_backend.storage import LocalFileStorage
from smriti_worker.diarization import SherpaOnnxDiarizer, SpeakerTurn
from smriti_worker.diarize import diarize_conversation, track_target
from smriti_worker.transcribe import transcribe_conversation

from .test_diarize import TURNS, FakeTranscriber, make_conversation, queue, storage  # noqa: F401

# --- the target, in the diarizer ----------------------------------------------------


class FakeResult:
    def __init__(self, speakers: int) -> None:
        self.num_speakers = speakers

    def sort_by_start_time(self) -> list[Any]:
        class Seg:
            def __init__(self, i: int) -> None:
                self.start, self.end, self.speaker = i, i + 0.5, i

        return [Seg(i) for i in range(self.num_speakers)]


class FakeEngine:
    sample_rate = 16000

    def __init__(self, natural: int) -> None:
        self.natural, self.clusters, self.runs = natural, None, []

    def set_config(self, config: Any) -> None:  # noqa: ANN401
        self.clusters = (
            config.clustering.num_clusters if config.clustering.num_clusters > 0 else None
        )

    def process(self, samples: Any) -> FakeResult:  # noqa: ANN401
        self.runs.append(self.clusters)
        return FakeResult(self.clusters or self.natural)


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: ANN401
    import types

    import sherpa_onnx

    from smriti_backend.settings import get_settings

    fake = FakeEngine(natural=2)
    d = SherpaOnnxDiarizer(get_settings())
    d._config = types.SimpleNamespace(clustering=sherpa_onnx.FastClusteringConfig(threshold=0.5))
    monkeypatch.setattr(d, "_load", lambda: fake)
    monkeypatch.setattr(
        "faster_whisper.audio.decode_audio", lambda audio, sampling_rate: [0.0] * 10
    )
    return d, fake


def test_too_few_voices_are_clustered_again_into_the_target(engine: Any) -> None:  # noqa: ANN401
    d, fake = engine
    turns = d.diarize(b"x", num_speakers=4)
    assert fake.runs == [None, 4] and len({t.speaker for t in turns}) == 4


def test_more_voices_than_the_target_are_kept(engine: Any) -> None:  # noqa: ANN401
    d, fake = engine
    fake.natural = 5
    turns = d.diarize(b"x", num_speakers=3)
    assert fake.runs == [None] and len({t.speaker for t in turns}) == 5  # not a cap


def test_the_engine_goes_back_to_the_threshold_after_a_target(engine: Any) -> None:  # noqa: ANN401
    d, fake = engine
    assert len({t.speaker for t in d.diarize(b"x", num_speakers=19)}) == 19
    assert fake.runs == [None, 19]
    assert d.diarize(b"x") and fake.runs[-1] is None  # back to the threshold


def test_the_online_system_track_target_leaves_out_me() -> None:
    assert (track_target(4, True), track_target(4, False), track_target(None, True)) == (3, 4, None)
    assert track_target(1, True) == 1


# --- in the diarize stage -------------------------------------------------------------


class RecordingDiarizer:
    model_name = "fake-diarizer:test"

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []

    def diarize(self, audio: BinaryIO, **kwargs: Any) -> list[SpeakerTurn]:  # noqa: ANN401
        self.asked.append(kwargs)
        return TURNS[audio.read()]


pytestmark = pytest.mark.integration


def test_the_attendees_or_the_meeting_number_are_the_target_and_reidentify_too(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,  # noqa: F811
    queue: PostgresJobQueue,  # noqa: F811
) -> None:
    from datetime import UTC, datetime

    cid = make_conversation(sessions, storage)
    transcribe_conversation(cid, sessions, storage, FakeTranscriber(), queue)
    with sessions.begin() as db:
        owner = db.get(Conversation, cid).owner_id  # type: ignore[union-attr]
        for name in ("A", "B", "C"):
            db.add(MeetingAttendee(conversation_id=cid, display_name=name, added_by=owner))
    d = RecordingDiarizer()
    first = diarize_conversation(cid, sessions, storage, d, queue)
    assert first is not None
    assert {a["num_speakers"] for a in d.asked} == {3} and all(
        a.keys() == {"num_speakers"} for a in d.asked
    )

    with sessions.begin() as db:
        db.get(Conversation, cid).expected_speakers = 5  # type: ignore[union-attr]
        db.add(SpeakerName(conversation_id=cid, speaker_label="Speaker 1", display_name="X"))
    d = RecordingDiarizer()
    request = {"num_speakers": 2, "requested_at": datetime.now(UTC).isoformat()}
    again = diarize_conversation(cid, sessions, storage, d, queue, reidentify=request)
    assert again is not None and again != first
    assert d.asked and all(a == {"num_speakers": 2} for a in d.asked)  # a target, as always
    with sessions() as db:
        diarized = db.scalars(
            select(Transcript).where(
                Transcript.conversation_id == cid, Transcript.kind == TranscriptKind.DIARIZED
            )
        ).all()
        assert len(diarized) == 2  # a new version; the old one is kept
        # The confirmed name stays, on the same speech (10.53: never cleared).
        names = db.scalars(select(SpeakerName).where(SpeakerName.conversation_id == cid)).all()
        assert [(n.speaker_label, n.display_name) for n in names] == [("Speaker 1", "X")]
        newest = max(diarized, key=lambda t: t.created_at)
        labels = {
            (s.source.value, s.start_ms): s.speaker_label
            for s in db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.transcript_id == newest.id)
            )
        }
        old = {
            (s.source.value, s.start_ms): s.speaker_label
            for s in db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.transcript_id == first)
            )
        }
        assert all(labels[k] == "Speaker 1" for k, v in old.items() if v == "Speaker 1")
    # The same request again (a retried job) does nothing.
    assert (
        diarize_conversation(cid, sessions, storage, RecordingDiarizer(), queue, reidentify=request)
        is None
    )
    _ = uuid.uuid4()
