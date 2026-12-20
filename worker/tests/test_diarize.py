"""The diarize stage end to end on the database, with fakes for both models."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import smriti_worker.diarize as diarize_module
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.runs.models import PipelineRun
from smriti_backend.storage import LocalFileStorage
from smriti_worker.asr import AsrResult, AsrSegment, AsrWord
from smriti_worker.diarization import SpeakerTurn
from smriti_worker.diarize import DiarizationInputError, diarize_conversation, enqueue_missing
from smriti_worker.transcribe import transcribe_conversation

pytestmark = pytest.mark.integration

MIC_AUDIO = b"mic audio"
SYSTEM_AUDIO = b"system audio"

ASR = {
    # Two people at the mic; the second segment changes speaker halfway.
    MIC_AUDIO: AsrResult(
        "hi",
        0.8,
        8000,
        [
            AsrSegment(0, 1500, "Chalo shuru karein", None, -0.2, 0.01,
                       [AsrWord(0, 500, " Chalo", 0.9), AsrWord(550, 1000, " shuru", 0.9),
                        AsrWord(1050, 1500, " karein", 0.9)]),
            AsrSegment(4000, 7800, "Deadline Friday? Haan Friday.", None, -0.2, 0.01,
                       [AsrWord(4000, 4600, " Deadline", 0.9), AsrWord(4650, 5300, " Friday?", 0.9),
                        AsrWord(6000, 6500, " Haan", 0.9), AsrWord(6550, 7800, " Friday.", 0.9)]),
        ],
    ),
    SYSTEM_AUDIO: AsrResult(
        "en", 0.9, 8000,
        [AsrSegment(2000, 3500, "Hello everyone", None, -0.2, 0.01, [])],
    ),
}  # fmt: skip

TURNS = {
    MIC_AUDIO: [SpeakerTurn(0, 1600, 0), SpeakerTurn(3900, 5400, 0), SpeakerTurn(5900, 8000, 1)],
    SYSTEM_AUDIO: [SpeakerTurn(1900, 3600, 0)],
}


class FakeTranscriber:
    model_name = "fake-asr:test"

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        return ASR[audio.read()]


class FakeDiarizer:
    model_name = "fake-diarizer:test"

    def __init__(self) -> None:
        self.calls = 0

    def diarize(self, audio: BinaryIO) -> list[SpeakerTurn]:
        self.calls += 1
        return TURNS[audio.read()]


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)


def make_conversation(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    meeting_type: MeetingType = MeetingType.IN_ROOM,
) -> uuid.UUID:
    """In-room by default: every track is diarized the same way (online meetings,
    where the mic is "Me" and its echo is removed, are tested in test_echo.py)."""
    with sessions.begin() as session:
        owner = create_local_user(session, username=f"u{uuid.uuid4().hex[:8]}", password="x" * 12)
        conversation = Conversation(
            title="Standup",
            owner_id=owner.id,
            meeting_type=meeting_type,
            recording_completed_at=datetime.now(UTC),
        )
        session.add(conversation)
        session.flush()
        for source, data in ((TrackSource.MIC, MIC_AUDIO), (TrackSource.SYSTEM, SYSTEM_AUDIO)):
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


@pytest.fixture
def transcribed(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> uuid.UUID:
    conversation_id = make_conversation(sessions, storage)
    transcribe_conversation(conversation_id, sessions, storage, FakeTranscriber(), queue)
    return conversation_id


def segments_of(session: Session, transcript_id: uuid.UUID) -> list[TranscriptSegment]:
    return list(
        session.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == transcript_id)
            .order_by(TranscriptSegment.start_ms)
        )
    )


def test_writes_a_labelled_version_and_leaves_raw_untouched(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    transcribed: uuid.UUID,
) -> None:
    with sessions() as session:
        raw = session.scalars(select(Transcript)).one()
        raw_before = [(s.id, s.text, s.speaker_label) for s in segments_of(session, raw.id)]

    transcript_id = diarize_conversation(transcribed, sessions, storage, FakeDiarizer(), queue)

    assert transcript_id is not None
    with sessions() as session:
        version = session.get(Transcript, transcript_id)
        assert version is not None
        segments = segments_of(session, transcript_id)
        raw_after = [(s.id, s.text, s.speaker_label) for s in segments_of(session, raw.id)]
        raw_by_id = {s.id: s for s in segments_of(session, raw.id)}
        audit = session.scalars(
            select(AuditLog).where(AuditLog.resource_id == str(transcript_id))
        ).one()

    assert (version.kind, version.derived_from_id) == (TranscriptKind.DIARIZED, raw.id)
    assert version.model == "fake-diarizer:test"
    assert raw_after == raw_before  # rule 2
    assert [(s.start_ms, s.source, s.speaker_label, s.text) for s in segments] == [
        (0, TrackSource.MIC, "Speaker 1", "Chalo shuru karein"),
        (2000, TrackSource.SYSTEM, "Speaker 2", "Hello everyone"),
        (4000, TrackSource.MIC, "Speaker 1", "Deadline Friday?"),
        (6000, TrackSource.MIC, "Speaker 3", "Haan Friday."),
    ]
    # Every segment traces back to the raw segment it came from.
    assert [raw_by_id[s.source_segment_id].text for s in segments] == [
        "Chalo shuru karein",
        "Hello everyone",
        "Deadline Friday? Haan Friday.",
        "Deadline Friday? Haan Friday.",
    ]
    assert audit.actor_user_id is None
    assert audit.details["speaker_count"] == 3
    with sessions() as session:
        # Next: the PII screen (which then queues summarize and index), and speaker
        # suggestions from enrolled attendees (10.13) and line levels (10.21), in the
        # same transaction.
        next_jobs = session.scalars(select(Job).where(Job.stage != "diarize")).all()
    assert sorted((j.stage, j.payload["conversation_id"]) for j in next_jobs) == [
        ("identify_speakers", str(transcribed)),
        ("measure_levels", str(transcribed)),
        ("screen", str(transcribed)),
    ]

    output = json.loads(storage.open(version.raw_output_key).read())
    assert output["derived_from"] == str(raw.id)
    mic = next(t for t in output["tracks"] if t["source"] == "mic")
    assert [t["label"] for t in mic["turns"]] == ["Speaker 1", "Speaker 1", "Speaker 3"]


def test_rerun_is_a_no_op(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    transcribed: uuid.UUID,
) -> None:
    diarize_conversation(transcribed, sessions, storage, FakeDiarizer(), queue)
    again = FakeDiarizer()

    assert diarize_conversation(transcribed, sessions, storage, again, queue) is None

    assert again.calls == 0


def test_needs_a_raw_transcript(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    conversation_id = make_conversation(sessions, storage)
    with pytest.raises(DiarizationInputError):
        diarize_conversation(conversation_id, sessions, storage, FakeDiarizer(), queue)
    with pytest.raises(DiarizationInputError):
        diarize_conversation(uuid.uuid4(), sessions, storage, FakeDiarizer(), queue)


def test_database_failure_removes_the_output(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    transcribed: uuid.UUID,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr(diarize_module, "record", fail)
    with pytest.raises(RuntimeError):
        diarize_conversation(transcribed, sessions, storage, FakeDiarizer(), queue)

    assert list((tmp_path / "storage").glob("**/diarization.json")) == []
    with sessions() as session:
        assert (
            session.scalars(
                select(Transcript).where(Transcript.kind == TranscriptKind.DIARIZED)
            ).all()
            == []
        )


def test_backfill_enqueues_only_what_is_missing(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    transcribed: uuid.UUID,
) -> None:
    done = make_conversation(sessions, storage)
    transcribe_conversation(done, sessions, storage, FakeTranscriber(), queue)
    diarize_conversation(done, sessions, storage, FakeDiarizer(), queue)
    make_conversation(sessions, storage)  # not transcribed
    with sessions.begin() as session:
        # As if both automatic diarize jobs had already run and failed.
        for job in session.scalars(select(Job)):
            job.transition(JobStatus.RUNNING)
            job.transition(JobStatus.FAILED)

    assert enqueue_missing(sessions, queue) == [transcribed]
    # A second backfill sees the job that is now waiting.
    assert enqueue_missing(sessions, queue) == []


def test_a_retranscription_is_diarized_and_becomes_current(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    transcribed: uuid.UUID,
) -> None:
    first_diarized = diarize_conversation(transcribed, sessions, storage, FakeDiarizer(), queue)
    with sessions() as session:
        first_raw = session.scalars(
            select(Transcript.id).where(Transcript.kind == TranscriptKind.RAW_ASR)
        ).one()
        old_lines = [(s.id, s.text, s.speaker_label) for s in segments_of(session, first_diarized)]  # type: ignore[arg-type]
    new_raw = transcribe_conversation(
        transcribed, sessions, storage, FakeTranscriber(), queue, replaces=first_raw
    )
    with sessions.begin() as session:
        for job in session.scalars(select(Job)):  # as if the queued jobs had all run
            job.transition(JobStatus.RUNNING)
            job.transition(JobStatus.SUCCEEDED)

    # The new raw version is not diarized yet: the backfill finds it.
    assert enqueue_missing(sessions, queue) == [transcribed]
    second_diarized = diarize_conversation(transcribed, sessions, storage, FakeDiarizer(), queue)

    assert second_diarized is not None and second_diarized != first_diarized
    with sessions() as session:
        version = session.get(Transcript, second_diarized)
        current = session.scalars(
            select(Transcript.id).where(
                Transcript.conversation_id == transcribed,
                Transcript.id.in_(current_transcript_ids()),
            )
        ).one()
        still = [(s.id, s.text, s.speaker_label) for s in segments_of(session, first_diarized)]  # type: ignore[arg-type]
    assert version is not None and version.derived_from_id == new_raw
    assert current == second_diarized  # readers now see the new version, once
    assert still == old_lines  # the old versions are kept unchanged (rule 2)
    assert diarize_conversation(transcribed, sessions, storage, FakeDiarizer(), queue) is None
    assert enqueue_missing(sessions, queue) == []


def test_a_run_again_version_waits_and_keeps_the_voices_labels(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    transcribed: uuid.UUID,
) -> None:
    """Run again (10.62): the run's version is diarized but not current, takes the
    current version's labels for the same voices and queues nothing after it."""
    first = diarize_conversation(transcribed, sessions, storage, FakeDiarizer(), queue)
    with sessions.begin() as session:
        first_raw = session.scalars(
            select(Transcript.id).where(Transcript.kind == TranscriptKind.RAW_ASR)
        ).one()
        # The current version's speakers were relabelled by a person's decisions.
        for s in segments_of(session, first):  # type: ignore[arg-type]
            if s.speaker_label == "Speaker 2":
                s.speaker_label = "Speaker 7"
        session.get(Conversation, transcribed).current_transcript_id = first_raw  # type: ignore[union-attr]
        run = PipelineRun(
            conversation_id=transcribed,
            kind="transcribe",
            model="fake",
            base_transcript_id=first_raw,
        )
        session.add(run)
        session.flush()
        run_id = run.id
        for job in session.scalars(select(Job)):
            job.transition(JobStatus.RUNNING)
            job.transition(JobStatus.SUCCEEDED)
    new_raw = transcribe_conversation(
        transcribed, sessions, storage, FakeTranscriber(), queue, replaces=first_raw, run_id=run_id
    )
    with sessions() as session:
        assert session.get(PipelineRun, run_id).result_transcript_id == new_raw  # type: ignore[union-attr]
        [diarize_job] = session.scalars(
            select(Job).where(Job.stage == "diarize", Job.status == JobStatus.PENDING)
        ).all()
        assert diarize_job.payload["run_id"] == str(run_id)
    second = diarize_conversation(
        transcribed, sessions, storage, FakeDiarizer(), queue, run_id=run_id
    )
    with sessions() as session:
        current = session.scalars(
            select(Transcript.id).where(
                Transcript.conversation_id == transcribed,
                Transcript.id.in_(current_transcript_ids()),
            )
        ).one()
        assert current == first  # the run's version waits to be chosen
        labels = {s.speaker_label for s in segments_of(session, second)}  # type: ignore[arg-type]
        assert "Speaker 7" in labels and "Speaker 2" not in labels
        later = session.scalars(
            select(Job.stage).where(Job.status == JobStatus.PENDING, Job.stage != "diarize")
        ).all()
        assert later == []
