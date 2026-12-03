"""A recording continued later (plan 10.22): the parts are joined into one timeline,
only the new part is transcribed and added to the earlier lines, and diarization of
the joined audio keeps the labels speakers already had."""

import io
import json
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.confidence import SegmentWords
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    SpeakerName,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import PostgresJobQueue
from smriti_backend.recordings.models import AudioTrack, TrackAudio
from smriti_backend.recordings.parts import current_audio
from smriti_backend.storage import LocalFileStorage
from smriti_worker.asr import AsrResult, AsrSegment, AsrWord
from smriti_worker.diarization import SpeakerTurn
from smriti_worker.diarize import ME, Piece, carry_labels, diarize_conversation
from smriti_worker.joining import ensure_joined
from smriti_worker.transcribe import load_work, transcribe_conversation

pytestmark = pytest.mark.integration


def wav(ms: int, value: int) -> bytes:
    """16 kHz mono with a constant sample value, to tell the parts apart."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16_000)
        w.writeframes(np.full(16 * ms, value, dtype="<i2").tobytes())
    return out.getvalue()


FIRST = wav(2000, 1000)
SECOND = wav(1500, 2000)
SYSTEM_FIRST = wav(3000, 3000)


def segment(start_ms: int, end_ms: int, text: str) -> AsrSegment:
    return AsrSegment(
        start_ms=start_ms,
        end_ms=end_ms,
        text=text,
        language="en",
        avg_logprob=-0.2,
        no_speech_prob=0.01,
        words=[AsrWord(start_ms, end_ms, text, 0.9)],
    )


RESULTS = {
    FIRST: AsrResult("en", 0.9, 2000, [segment(0, 1800, "first part")]),
    SECOND: AsrResult("en", 0.9, 1500, [segment(200, 1200, "second part")]),
    SYSTEM_FIRST: AsrResult("en", 0.9, 3000, [segment(100, 2500, "remote side")]),
}


class FakeTranscriber:
    model_name = "fake:test"

    def __init__(self) -> None:
        self.heard: list[bytes] = []

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        data = audio.read()
        self.heard.append(data)
        return RESULTS[data]


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)


def meeting(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    parts: dict[int, dict[TrackSource, bytes]],
    meeting_type: MeetingType = MeetingType.IN_ROOM,
    *,
    recording_parts: int | None = None,
    completed: bool = True,
) -> uuid.UUID:
    with sessions.begin() as db:
        owner = create_local_user(db, username=f"u{uuid.uuid4().hex[:8]}", password="x" * 12)
        c = Conversation(
            title="Parts",
            owner_id=owner.id,
            meeting_type=meeting_type,
            recording_completed_at=datetime.now(UTC) if completed else None,
            recording_parts=recording_parts or len(parts),
        )
        db.add(c)
        db.flush()
        for part, tracks in parts.items():
            for source, data in tracks.items():
                add_track(db, storage, c.id, source, part, data)
        return c.id


def add_track(
    db: Session,
    storage: LocalFileStorage,
    cid: uuid.UUID,
    source: TrackSource,
    part: int,
    data: bytes,
) -> None:
    key = f"conversations/{cid}/audio/{source.value}-{part}-{uuid.uuid4()}.wav"
    storage.save(key, data)
    db.add(
        AudioTrack(
            conversation_id=cid,
            source=source,
            part=part,
            storage_key=key,
            content_type="audio/wav",
            size_bytes=len(data),
            sha256="0" * 64,
        )
    )


def lines(sessions: sessionmaker[Session], transcript_id: uuid.UUID) -> list[tuple]:
    with sessions() as db:
        return [
            (s.source.value, s.start_ms, s.end_ms, s.text)
            for s in db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.transcript_id == transcript_id)
                .order_by(TranscriptSegment.start_ms)
            )
        ]


def test_only_the_new_part_is_transcribed_and_added_after_the_first(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    cid = meeting(sessions, storage, {0: {TrackSource.MIC: FIRST}})
    asr = FakeTranscriber()
    first = transcribe_conversation(cid, sessions, storage, asr, queue)
    assert first is not None

    # The owner continues the recording: part 1.
    with sessions.begin() as db:
        add_track(db, storage, cid, TrackSource.MIC, 1, SECOND)
        db.get(Conversation, cid).recording_parts = 2  # type: ignore[union-attr]
    second = transcribe_conversation(cid, sessions, storage, asr, queue)

    assert second is not None
    assert asr.heard == [FIRST, SECOND]  # part 0 was not transcribed again
    # Part 1 starts where part 0 ended (2 s): its line is shifted by 2000 ms.
    assert lines(sessions, second) == [
        ("mic", 0, 1800, "first part"),
        ("mic", 2200, 3200, "second part"),
    ]
    with sessions() as db:
        version = db.get(Transcript, second)
        assert version is not None and version.audio_parts == 2
        words = db.scalars(select(SegmentWords).where(SegmentWords.transcript_id == second)).all()
        assert sorted(w.words[0][0] for w in words) == [0, 2200]
        joined = db.scalars(select(TrackAudio).where(TrackAudio.conversation_id == cid)).one()
        assert (joined.parts, joined.offsets_ms, joined.duration_ms) == (2, [0, 2000], 3500)
        audio = current_audio(db, cid)[TrackSource.MIC]
        assert (audio.parts, audio.content_type) == (2, "audio/wav")
        raw_key = version.raw_output_key
    with storage.open(raw_key) as f:  # type: ignore[arg-type]
        raw = json.load(f)
    assert raw["audio_parts"] == 2 and raw["base"] == str(first)
    assert [(t["source"], t["part"]) for t in raw["tracks"]] == [("mic", 0), ("mic", 1)]
    # Done: running again changes nothing.
    assert transcribe_conversation(cid, sessions, storage, asr, queue) is None
    assert len(asr.heard) == 2


def test_an_open_part_is_not_transcribed_yet(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    cid = meeting(
        sessions,
        storage,
        {0: {TrackSource.MIC: FIRST}, 1: {TrackSource.MIC: SECOND}},
        recording_parts=2,
        completed=False,
    )
    work = load_work(sessions, cid, None)
    assert work is not None
    assert (work.audio_parts, [t.part for t in work.tracks]) == (1, [0])


def test_a_source_missing_from_a_part_is_silence_there(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    cid = meeting(
        sessions,
        storage,
        {
            0: {TrackSource.MIC: FIRST, TrackSource.SYSTEM: SYSTEM_FIRST},
            1: {TrackSource.MIC: SECOND},
        },
        MeetingType.ONLINE,
    )
    joined = ensure_joined(sessions, storage, cid, 2)

    # Part 1 starts after the longer track of part 0 (system, 3 s), on both tracks.
    assert joined.offsets_ms == [0, 3000]
    with storage.open(joined.keys[TrackSource.SYSTEM]) as f, wave.open(f) as w:
        system = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    with storage.open(joined.keys[TrackSource.MIC]) as f, wave.open(f) as w:
        mic = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    assert len(system) == len(mic) == 16 * 4500
    assert set(system[16 * 3000 :]) == {0}
    assert mic[16 * 1000] == 1000 and set(mic[16 * 2000 : 16 * 3000]) == {0}
    assert mic[16 * 3500] == 2000
    # Built once.
    assert ensure_joined(sessions, storage, cid, 2) == joined


def test_carry_labels_keeps_the_voices_labels() -> None:
    mic = TrackSource.MIC
    pieces = [
        Piece(uuid.uuid4(), mic, 0, 1000, "a", None, 0),  # type: ignore[arg-type]
        Piece(uuid.uuid4(), mic, 1000, 2000, "b", None, 1),  # type: ignore[arg-type]
        Piece(uuid.uuid4(), mic, 3000, 4000, "c", None, 2),  # type: ignore[arg-type]
    ]
    # New numbering by first appearance: 0 -> Speaker 1, 1 -> Speaker 2, 2 -> Speaker 3.
    labels = {(mic, 0): "Speaker 1", (mic, 1): "Speaker 2", (mic, 2): "Speaker 3"}
    # Before, the first voice was "Speaker 2" and the second "Speaker 1".
    previous = [(mic, 0, 1000, "Speaker 2"), (mic, 1000, 2000, "Speaker 1")]

    out = carry_labels(labels, pieces, previous)

    assert out == {(mic, 0): "Speaker 2", (mic, 1): "Speaker 1", (mic, 2): "Speaker 3"}
    assert ME == 0


class JoinedDiarizer:
    model_name = "fake-diarizer:test"

    def diarize(self, audio: BinaryIO, **_: object) -> list[SpeakerTurn]:
        with wave.open(audio) as w:
            assert w.getnframes() == 16 * 3500  # the joined timeline, not one part
        # One voice in both parts; numbered afresh it would be "Speaker 1".
        return [SpeakerTurn(0, 2000, 0), SpeakerTurn(2000, 3500, 0)]


def test_diarizing_the_joined_audio_keeps_confirmed_names(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    cid = meeting(sessions, storage, {0: {TrackSource.MIC: FIRST}})
    asr = FakeTranscriber()
    transcribe_conversation(cid, sessions, storage, asr, queue)
    # The first diarized version: the voice was "Speaker 2", named by the owner.
    with sessions.begin() as db:
        raw = db.scalars(select(Transcript).where(Transcript.conversation_id == cid)).one()
        version = Transcript(
            conversation_id=cid,
            kind=TranscriptKind.DIARIZED,
            derived_from_id=raw.id,
            provider="faster_whisper",
            model="x",
        )
        db.add(version)
        db.flush()
        db.add(
            TranscriptSegment(
                conversation_id=cid,
                transcript_id=version.id,
                source=TrackSource.MIC,
                speaker_label="Speaker 2",
                start_ms=0,
                end_ms=1800,
                text="first part",
            )
        )
        db.add(SpeakerName(conversation_id=cid, speaker_label="Speaker 2", display_name="Asha"))
        add_track(db, storage, cid, TrackSource.MIC, 1, SECOND)
        db.get(Conversation, cid).recording_parts = 2  # type: ignore[union-attr]
    transcribe_conversation(cid, sessions, storage, asr, queue)

    new = diarize_conversation(cid, sessions, storage, JoinedDiarizer(), queue)

    assert new is not None
    with sessions() as db:
        labels = {
            s.text: s.speaker_label
            for s in db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.transcript_id == new)
            )
        }
        names = db.scalars(
            select(SpeakerName.speaker_label).where(SpeakerName.conversation_id == cid)
        ).all()
    assert names == ["Speaker 2"]  # kept
    # The voice keeps its label (and so its name), in the new part too.
    assert labels == {"first part": "Speaker 2", "second part": "Speaker 2"}
