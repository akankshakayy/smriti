"""The transcribe stage, with a fake transcriber in place of the real model."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

import smriti_worker.transcribe as transcribe_module
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.confidence import SegmentWords, backfill_words
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import Job, PostgresJobQueue
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.storage import LocalFileStorage
from smriti_worker.asr import AsrResult, AsrSegment, AsrWord
from smriti_worker.transcribe import TranscriptionInputError, transcribe_conversation

pytestmark = pytest.mark.integration

MIC_AUDIO = b"mic audio"
SYSTEM_AUDIO = b"system audio"


def segment(start_ms: int, text: str) -> AsrSegment:
    return AsrSegment(
        start_ms=start_ms,
        end_ms=start_ms + 1000,
        text=text,
        language=None,
        avg_logprob=-0.2,
        no_speech_prob=0.01,
        words=[AsrWord(start_ms, start_ms + 500, text.split()[0], 0.9)],
    )


RESULTS = {
    MIC_AUDIO: AsrResult("hi", 0.8, 5000, [segment(0, "Namaste sabko"), segment(3000, "Chalo")]),
    SYSTEM_AUDIO: AsrResult("en", 0.9, 5000, [segment(1500, "Hello everyone")]),
}


class FakeTranscriber:
    model_name = "fake:test"

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        self.calls += 1
        return RESULTS[audio.read()]


class BrokenTranscriber(FakeTranscriber):
    def transcribe(self, audio: BinaryIO) -> AsrResult:
        raise RuntimeError("model crashed")


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)


def make_conversation(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    tracks: dict[TrackSource, bytes],
    *,
    completed: bool = True,
) -> uuid.UUID:
    with sessions.begin() as session:
        owner = create_local_user(session, username=f"u{uuid.uuid4().hex[:8]}", password="x" * 12)
        conversation = Conversation(
            title="Standup",
            owner_id=owner.id,
            meeting_type=MeetingType.ONLINE,
            recording_completed_at=datetime.now(UTC) if completed else None,
        )
        session.add(conversation)
        session.flush()
        for source, data in tracks.items():
            key = f"conversations/{conversation.id}/audio/{source.value}.wav"
            storage.save(key, data)
            session.add(
                AudioTrack(
                    conversation_id=conversation.id,
                    source=source,
                    storage_key=key,
                    content_type="audio/wav",
                    size_bytes=len(data),
                    sha256="0" * 64,
                )
            )
        return conversation.id


def stored_transcripts(storage_root: Path) -> list[Path]:
    return sorted(storage_root.glob("conversations/*/transcripts/*/*.json"))


BOTH_TRACKS = {TrackSource.MIC: MIC_AUDIO, TrackSource.SYSTEM: SYSTEM_AUDIO}


def test_transcribes_every_track_into_one_raw_version(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    tmp_path: Path,
) -> None:
    conversation_id = make_conversation(sessions, storage, BOTH_TRACKS)

    transcript_id = transcribe_conversation(
        conversation_id, sessions, storage, FakeTranscriber(), queue
    )

    assert transcript_id is not None
    with sessions() as session:
        transcript = session.get(Transcript, transcript_id)
        assert transcript is not None
        assert transcript.kind == TranscriptKind.RAW_ASR
        assert transcript.model == "fake:test"
        segments = session.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == transcript_id)
            .order_by(TranscriptSegment.start_ms)
        ).all()
        audit = session.scalars(select(AuditLog).where(AuditLog.resource_type == "transcript"))
        [entry] = audit.all()

    assert [(s.start_ms, s.source, s.text) for s in segments] == [
        (0, TrackSource.MIC, "Namaste sabko"),
        (1500, TrackSource.SYSTEM, "Hello everyone"),
        (3000, TrackSource.MIC, "Chalo"),
    ]
    # Speaker identity is not guessed from the track.
    assert all(s.speaker_label is None for s in segments)
    assert entry.actor_user_id is None
    assert entry.details["segment_count"] == 3

    # Diarization is queued in the same transaction.
    with sessions() as session:
        [job] = session.scalars(select(Job)).all()
    assert (job.stage, job.payload) == ("diarize", {"conversation_id": str(conversation_id)})

    # The full model output is kept unmodified, including word timings.
    raw = json.loads(storage.open(transcript.raw_output_key).read())
    assert raw["model"] == "fake:test"
    assert [t["source"] for t in raw["tracks"]] == ["mic", "system"]
    assert raw["tracks"][0]["language"] == "hi"
    assert raw["tracks"][0]["segments"][0]["words"][0]["word"] == "Namaste"


def test_rerun_is_a_no_op(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    conversation_id = make_conversation(sessions, storage, BOTH_TRACKS)
    transcribe_conversation(conversation_id, sessions, storage, FakeTranscriber(), queue)
    again = FakeTranscriber()

    assert transcribe_conversation(conversation_id, sessions, storage, again, queue) is None

    assert again.calls == 0
    with sessions() as session:
        assert len(session.scalars(select(Transcript)).all()) == 1


@pytest.mark.parametrize(
    ("tracks", "completed"),
    [({TrackSource.MIC: MIC_AUDIO}, False), ({}, True)],
    ids=["recording-not-complete", "no-tracks"],
)
def test_unusable_conversations_are_refused(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    tracks: dict[TrackSource, bytes],
    completed: bool,
) -> None:
    conversation_id = make_conversation(sessions, storage, tracks, completed=completed)
    with pytest.raises(TranscriptionInputError):
        transcribe_conversation(conversation_id, sessions, storage, FakeTranscriber(), queue)


def test_unknown_conversation_is_refused(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    with pytest.raises(TranscriptionInputError):
        transcribe_conversation(uuid.uuid4(), sessions, storage, FakeTranscriber(), queue)


def test_model_failure_writes_nothing(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    tmp_path: Path,
) -> None:
    conversation_id = make_conversation(sessions, storage, BOTH_TRACKS)

    with pytest.raises(RuntimeError):
        transcribe_conversation(conversation_id, sessions, storage, BrokenTranscriber(), queue)

    assert stored_transcripts(tmp_path / "storage") == []
    with sessions() as session:
        assert session.scalars(select(Transcript)).all() == []
        assert session.scalars(select(Job)).all() == []


def test_database_failure_removes_the_raw_output(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id = make_conversation(sessions, storage, BOTH_TRACKS)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr(transcribe_module, "record", fail)
    with pytest.raises(RuntimeError):
        transcribe_conversation(conversation_id, sessions, storage, FakeTranscriber(), queue)

    assert stored_transcripts(tmp_path / "storage") == []
    with sessions() as session:
        assert session.scalars(select(Transcript)).all() == []
        assert session.scalars(select(Job)).all() == []


def test_retranscription_adds_a_version_and_leaves_the_old_one_untouched(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    conversation_id = make_conversation(sessions, storage, BOTH_TRACKS)
    first = transcribe_conversation(conversation_id, sessions, storage, FakeTranscriber(), queue)
    assert first is not None
    with sessions() as session:
        old = session.get(Transcript, first)
        assert old is not None
        old_key = old.raw_output_key
        old_rows = [
            (s.id, s.text)
            for s in session.scalars(
                select(TranscriptSegment).where(TranscriptSegment.transcript_id == first)
            )
        ]
    old_raw = storage.open(old_key).read()

    second = transcribe_conversation(
        conversation_id, sessions, storage, FakeTranscriber(), queue, replaces=first
    )

    assert second is not None and second != first
    with sessions() as session:
        assert session.get(Transcript, second).kind == TranscriptKind.RAW_ASR  # type: ignore[union-attr]
        assert [
            (s.id, s.text)
            for s in session.scalars(
                select(TranscriptSegment).where(TranscriptSegment.transcript_id == first)
            )
        ] == old_rows
        jobs = session.scalars(select(Job).order_by(Job.created_at)).all()
        [entry] = session.scalars(select(AuditLog).where(AuditLog.resource_id == str(second))).all()
    assert storage.open(old_key).read() == old_raw  # rule 2: the old raw output is unchanged
    new_raw = json.loads(
        storage.open(f"conversations/{conversation_id}/transcripts/{second}/raw_asr.json").read()
    )
    assert new_raw["replaces"] == str(first)
    assert entry.details["replaces"] == str(first)
    # Each version queues diarization of itself.
    assert [j.stage for j in jobs] == ["diarize", "diarize"]


def test_retranscription_rerun_is_a_no_op(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    conversation_id = make_conversation(sessions, storage, BOTH_TRACKS)
    first = transcribe_conversation(conversation_id, sessions, storage, FakeTranscriber(), queue)
    transcribe_conversation(
        conversation_id, sessions, storage, FakeTranscriber(), queue, replaces=first
    )
    again = FakeTranscriber()

    # A retried job names the version it replaced, which is no longer the newest.
    assert (
        transcribe_conversation(conversation_id, sessions, storage, again, queue, replaces=first)
        is None
    )
    assert again.calls == 0
    with sessions() as session:
        assert len(session.scalars(select(Transcript)).all()) == 2


def test_retranscription_must_name_a_raw_version_of_the_conversation(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    one = make_conversation(sessions, storage, BOTH_TRACKS)
    other = make_conversation(sessions, storage, BOTH_TRACKS)
    other_raw = transcribe_conversation(other, sessions, storage, FakeTranscriber(), queue)

    for replaces in (uuid.uuid4(), other_raw):
        with pytest.raises(TranscriptionInputError):
            transcribe_conversation(
                one, sessions, storage, FakeTranscriber(), queue, replaces=replaces
            )


# --- per-word confidence (plans 4.6 / 14.1) ---------------------------------------


def test_transcription_stores_word_confidence_and_backfill_rebuilds_it(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    tmp_path: Path,
) -> None:
    cid = make_conversation(sessions, storage, BOTH_TRACKS)
    transcript_id = transcribe_conversation(cid, sessions, storage, FakeTranscriber(), queue)
    with sessions() as db:
        rows = {
            s.text: w.words
            for s, w in db.execute(
                select(TranscriptSegment, SegmentWords).join(
                    SegmentWords, SegmentWords.segment_id == TranscriptSegment.id
                )
            )
        }
        texts_before = sorted(db.scalars(select(TranscriptSegment.text)))
    assert rows == {
        "Namaste sabko": [[0, 500, "Namaste", 0.9]],
        "Hello everyone": [[1500, 2000, "Hello", 0.9]],
        "Chalo": [[3000, 3500, "Chalo", 0.9]],
    }
    # A meeting from before: no rows. The backfill reads them from the raw output.
    with sessions.begin() as db:
        db.execute(delete(SegmentWords))
    assert backfill_words(sessions, storage) == 3
    assert backfill_words(sessions, storage) == 0  # already done
    with sessions() as db:
        assert len(db.scalars(select(SegmentWords)).all()) == 3
        assert {w.transcript_id for w in db.scalars(select(SegmentWords))} == {transcript_id}
        assert sorted(db.scalars(select(TranscriptSegment.text))) == texts_before  # raw untouched
