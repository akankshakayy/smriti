"""Rule 1 in the transcribe stage: a cloud recognizer (Sarvam) gets no audio unless
ENVIRONMENT=development and the meeting is in CLOUD_ALLOWED_RECORDINGS. Refusals
are audited as denied; an allowed run records provider "sarvam" on the transcript,
keeps Sarvam's reply in the raw output, and audits the export."""

import json
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditAction, AuditLog, AuditOutcome
from smriti_backend.cloud import CloudNotAllowedError
from smriti_backend.conversations.models import TrackSource, Transcript
from smriti_backend.jobs import PostgresJobQueue
from smriti_backend.settings import Settings, get_settings
from smriti_backend.storage import LocalFileStorage
from smriti_worker.asr import AsrResult, AsrSegment
from smriti_worker.transcribe import transcribe_conversation

from .test_transcribe import make_conversation

pytestmark = pytest.mark.integration


class FakeSarvam:
    provider = "sarvam"
    is_cloud = True
    model_name = "sarvam:saaras:v4:codemix"

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        self.calls += 1
        reply = {"transcript": "Launch Friday ko hai.", "timestamps": {}}
        segment = AsrSegment(0, 2000, "Launch Friday ko hai.", "hi-IN", None, None)
        return AsrResult("hi-IN", None, 2000, [segment], provider_output=reply)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def run(sessions: sessionmaker[Session], storage: LocalFileStorage, settings: Settings) -> Any:  # noqa: ANN401
    cid = make_conversation(sessions, storage, {TrackSource.MIC: b"synthetic-audio"})
    fake = FakeSarvam()
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)

    def go() -> Any:  # noqa: ANN401
        return transcribe_conversation(cid, sessions, storage, fake, queue, settings=settings)

    return cid, fake, go


def audit(db: Session, outcome: AuditOutcome) -> list[AuditLog]:
    stmt = select(AuditLog).where(
        AuditLog.resource_type == "cloud_provider", AuditLog.outcome == outcome
    )
    return list(db.scalars(stmt))


@pytest.mark.parametrize("environment", ["pilot", "production", "development"])
def test_no_audio_leaves_unless_allowed(
    sessions: sessionmaker[Session], storage: LocalFileStorage, environment: str
) -> None:
    # In development too, when the meeting is not on the list.
    settings = get_settings().model_copy(
        update={"environment": environment, "cloud_allowed_recordings": frozenset()}
    )
    cid, fake, go = run(sessions, storage, settings)
    with pytest.raises(CloudNotAllowedError):
        go()
    assert fake.calls == 0
    with sessions() as db:
        assert db.scalars(select(Transcript)).all() == []
        [denied] = audit(db, AuditOutcome.DENIED)
        assert denied.details["meeting_ids"] == [str(cid)]
        assert denied.details["provider"] == "sarvam"


def test_an_allowed_meeting_is_transcribed_and_recorded(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    settings = get_settings().model_copy(update={"environment": "development"})
    cid, fake, _ = run(sessions, storage, settings)
    settings = settings.model_copy(update={"cloud_allowed_recordings": frozenset({cid})})
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    transcript_id = transcribe_conversation(cid, sessions, storage, fake, queue, settings=settings)

    assert fake.calls == 1
    with sessions() as db:
        t = db.get(Transcript, transcript_id)
        assert t is not None and t.provider == "sarvam" and t.model == fake.model_name
        raw = json.loads(storage.open(t.raw_output_key).read())  # type: ignore[arg-type]
        assert raw["provider"] == "sarvam"
        assert raw["tracks"][0]["provider_output"]["transcript"] == "Launch Friday ko hai."
        [export] = audit(db, AuditOutcome.SUCCESS)
        assert export.action == AuditAction.EXPORT
        assert export.details["meeting_ids"] == [str(cid)]
