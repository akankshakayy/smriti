"""Plan 16.7: the transcribe stage stores numbers (audio length, recognition time,
languages, providers tried) next to each raw version, and backfill-metrics fills
older versions from their raw output. Numbers and reasons only, no error text."""

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import Transcript
from smriti_backend.jobs import PostgresJobQueue
from smriti_backend.metrics.collect import backfill_runs
from smriti_backend.metrics.models import TranscriptionRun
from smriti_backend.storage import LocalFileStorage
from smriti_worker.transcribe import transcribe_conversation

from .test_transcribe import BOTH_TRACKS, FakeTranscriber, make_conversation

pytestmark = pytest.mark.integration


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)


def test_transcribe_stores_the_run_numbers(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    cid = make_conversation(sessions, storage, BOTH_TRACKS)
    transcript_id = transcribe_conversation(cid, sessions, storage, FakeTranscriber(), queue)

    with sessions() as db:
        run = db.get(TranscriptionRun, transcript_id)
        assert run is not None
        assert run.conversation_id == cid
        assert run.provider == "faster_whisper"
        assert run.model == "fake:test"
        assert run.audio_ms == 10_000  # two 5 s tracks
        assert run.recognition_ms is not None and run.recognition_ms >= 0
        assert run.total_ms is not None and run.total_ms >= run.recognition_ms
        assert run.billed_seconds is None  # a local engine bills nothing
        assert run.attempts == [{"provider": "faster_whisper", "outcome": "used"}]
        by_source = {t["source"]: t for t in run.tracks}
        assert by_source["mic"]["language"] == "hi"
        assert by_source["system"]["duration_ms"] == 5000
        assert by_source["mic"]["recognition_ms"] is not None


def test_backfill_fills_older_versions_from_raw_output(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    cid = make_conversation(sessions, storage, BOTH_TRACKS)
    transcript_id = transcribe_conversation(cid, sessions, storage, FakeTranscriber(), queue)
    assert transcript_id is not None
    # As if the version were made before the numbers were collected; an error message
    # in the raw output must not be copied.
    with sessions.begin() as db:
        db.execute(delete(TranscriptionRun).where(TranscriptionRun.transcript_id == transcript_id))
        key = db.get(Transcript, transcript_id).raw_output_key  # type: ignore[union-attr]
    raw = json.loads(storage.open(key).read())
    raw["attempts"].insert(
        0, {"provider": "sarvam", "outcome": "unavailable", "reason": "outage", "error": "boom 500"}
    )
    storage.save(key, json.dumps(raw).encode(), overwrite=True)

    assert backfill_runs(sessions, storage) == 1
    assert backfill_runs(sessions, storage) == 0  # idempotent

    with sessions() as db:
        run = db.scalars(
            select(TranscriptionRun).where(TranscriptionRun.conversation_id == cid)
        ).one()
        assert run.audio_ms == 10_000
        assert run.recognition_ms is None  # not measured back then
        assert run.attempts[0] == {
            "provider": "sarvam",
            "outcome": "unavailable",
            "reason": "outage",
        }
        assert "boom" not in json.dumps(run.attempts)


def test_unreadable_raw_output_is_skipped(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    cid = make_conversation(sessions, storage, BOTH_TRACKS)
    transcript_id = transcribe_conversation(cid, sessions, storage, FakeTranscriber(), queue)
    with sessions.begin() as db:
        db.execute(delete(TranscriptionRun).where(TranscriptionRun.transcript_id == transcript_id))
        key = db.get(Transcript, transcript_id).raw_output_key  # type: ignore[union-attr]
    storage.delete(key)
    assert backfill_runs(sessions, storage) == 0
    assert uuid.UUID(str(cid))
