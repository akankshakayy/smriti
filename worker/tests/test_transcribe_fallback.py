"""Plan 4.11 in the transcribe stage: ASR_PROVIDERS is a chain. Sarvam (cloud) first,
Whisper (on premises) when Sarvam is unavailable or not allowed for the meeting;
the provider and the reason are recorded on the version and in the raw output,
admins hear about real fallbacks and about a rejected key (which never falls back),
and Sarvam's billed seconds feed the credit meter with 80% / 100% alerts."""

import json
import uuid
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.asr_usage import ProviderUsageDay, usage
from smriti_backend.auth.models import Role
from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import TrackSource, Transcript
from smriti_backend.jobs import Job, PostgresJobQueue
from smriti_backend.notifications.models import Notification
from smriti_backend.settings import Settings, get_settings
from smriti_backend.storage import LocalFileStorage
from smriti_worker import stages
from smriti_worker.asr import AsrResult, AsrSegment, ProviderUnavailable
from smriti_worker.sarvam import SarvamAuthError
from smriti_worker.transcribe import Work, transcribe_conversation

from .test_transcribe import make_conversation

pytestmark = pytest.mark.integration


def result(text: str, billed: float | None = None) -> AsrResult:
    return AsrResult(
        "hi", None, 2000, [AsrSegment(0, 2000, text, "hi", None, None)], billed_seconds=billed
    )


class Sarvam:
    provider, is_cloud, model_name = "sarvam", True, "sarvam:saaras:v4:codemix"

    def __init__(self, error: Exception | None = None, billed: float = 3600.0) -> None:
        self.error, self.billed, self.calls = error, billed, 0

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        self.calls += 1
        if self.error:
            raise self.error
        return result("Sarvam text", self.billed)


class Whisper:
    provider, is_cloud, model_name = "faster_whisper", False, "faster-whisper:small"

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        self.calls += 1
        return result("Whisper text")


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)


def admin(sessions: sessionmaker[Session]) -> uuid.UUID:
    with sessions.begin() as db:
        return create_local_user(db, username="root", password="x" * 12, role=Role.ADMIN).id


def dev(*allowed: uuid.UUID, budget: float | None = None) -> Settings:
    return get_settings().model_copy(
        update={
            "environment": "development",
            "cloud_allowed_recordings": frozenset(allowed),
            "sarvam_monthly_budget_hours": budget,
        }
    )


def version(
    sessions: sessionmaker[Session], tid: uuid.UUID, storage: LocalFileStorage
) -> tuple[Transcript, dict[str, Any]]:
    with sessions() as db:
        t = db.get(Transcript, tid)
        assert t is not None
        return t, json.loads(storage.open(t.raw_output_key).read())  # type: ignore[arg-type]


def notes(sessions: sessionmaker[Session]) -> list[Notification]:
    with sessions() as db:
        return list(db.scalars(select(Notification)))


def test_no_credits_falls_back_to_whisper_and_tells_admins(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    root = admin(sessions)
    cid = make_conversation(sessions, storage, {TrackSource.MIC: b"synthetic-audio"})
    sarvam, whisper = (
        Sarvam(ProviderUnavailable("credits_exhausted", "402 No credits available.")),
        Whisper(),
    )
    tid = transcribe_conversation(
        cid, sessions, storage, sarvam, queue, settings=dev(cid), fallbacks=[whisper]
    )
    assert tid and sarvam.calls == 1 and whisper.calls == 1
    t, raw = version(sessions, tid, storage)
    assert (t.provider, t.fallback_reason, t.model) == (
        "faster_whisper",
        "credits_exhausted",
        whisper.model_name,
    )
    assert [a["outcome"] for a in raw["attempts"]] == ["unavailable", "used"]
    assert raw["attempts"][0]["reason"] == "credits_exhausted"
    [note] = notes(sessions)
    assert note.user_id == root and note.kind == "asr_fallback"
    assert note.payload == {
        "conversation_id": str(cid), "transcript_id": str(tid),
        "from": "sarvam", "to": "faster_whisper", "reason": "credits_exhausted",
    }  # fmt: skip
    with sessions() as db:
        assert db.scalars(select(ProviderUsageDay)).all() == []  # nothing billed


def test_a_meeting_not_allowed_for_cloud_goes_to_whisper_quietly(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    admin(sessions)
    cid = make_conversation(sessions, storage, {TrackSource.MIC: b"synthetic-audio"})
    sarvam, whisper = Sarvam(), Whisper()
    tid = transcribe_conversation(
        cid, sessions, storage, sarvam, queue, settings=dev(), fallbacks=[whisper]
    )
    t, _ = version(sessions, tid, storage)  # type: ignore[arg-type]
    assert sarvam.calls == 0  # no audio left the server (rule 1)
    assert (t.provider, t.fallback_reason) == ("faster_whisper", "not_allowed_for_cloud")
    assert notes(sessions) == []  # expected, not an incident


def test_sarvam_success_feeds_the_meter_and_budget_alerts_once(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    admin(sessions)
    settings = None
    kinds = []
    for hours in (0.5, 0.35, 0.2, 0.1):  # 50%, 85%, 105%, 115% of a 1 h budget
        cid = make_conversation(sessions, storage, {TrackSource.MIC: b"synthetic-audio"})
        settings = dev(cid, budget=1.0)
        tid = transcribe_conversation(
            cid, sessions, storage, Sarvam(billed=hours * 3600), queue, settings=settings
        )
        t, _ = version(sessions, tid, storage)  # type: ignore[arg-type]
        assert (t.provider, t.fallback_reason) == ("sarvam", None)
        kinds.append(
            sorted(
                n.payload["threshold_percent"] for n in notes(sessions) if n.kind == "sarvam_budget"
            )
        )
    assert kinds == [[], [80], [80, 100], [80, 100]]  # each threshold once a month
    with sessions() as db:
        meter = usage(db, settings)  # type: ignore[arg-type]
    assert meter.month_hours == pytest.approx(1.15) and meter.percent == pytest.approx(115.0)


@pytest.fixture
def stage_env(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    queue: PostgresJobQueue,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:  # noqa: ANN401
    monkeypatch.setattr(stages, "get_sessionmaker", lambda: sessions)
    monkeypatch.setattr(stages, "get_storage", lambda: storage)
    monkeypatch.setattr(stages, "get_job_queue", lambda: queue)

    def use(chain: list[Any]) -> None:
        monkeypatch.setattr(stages, "build_chain", lambda settings, names=None: chain)

    return use


def test_a_rejected_key_fails_the_job_and_alerts_admins_without_fallback(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    stage_env: Any,  # noqa: ANN401
) -> None:
    root = admin(sessions)
    cid = make_conversation(sessions, storage, {TrackSource.MIC: b"synthetic-audio"})
    whisper = Whisper()
    stage_env(
        [
            Sarvam(SarvamAuthError("Sarvam rejected the API key (403 invalid_api_key_error)")),
            whisper,
        ]
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(stages, "get_settings", lambda: dev(cid))
        with pytest.raises(stages.PermanentError, match="rejected the API key"):
            stages.transcribe({"conversation_id": str(cid)})
    assert whisper.calls == 0  # no silent fallback
    [note] = notes(sessions)
    assert (note.user_id, note.kind) == (root, "asr_auth_failed")
    with sessions() as db:
        assert db.scalars(select(Transcript)).all() == []


@pytest.mark.parametrize(
    ("reason", "permanent"),
    [("credits_exhausted", True), ("rate_limited", False), ("outage", False)],
)
def test_when_nothing_is_left_to_fall_back_to(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    stage_env: Any,  # noqa: ANN401
    reason: str,
    permanent: bool,
) -> None:
    cid = make_conversation(sessions, storage, {TrackSource.MIC: b"synthetic-audio"})
    stage_env([Sarvam(ProviderUnavailable(reason, f"Sarvam {reason}"))])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(stages, "get_settings", lambda: dev(cid))
        expected = stages.PermanentError if permanent else ProviderUnavailable
        with pytest.raises(expected):
            stages.transcribe({"conversation_id": str(cid)})


def test_explicit_providers_in_the_payload(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    monkeypatch.setattr(
        stages, "build_chain", lambda settings, names=None: seen.append(names) or [Whisper()]
    )
    monkeypatch.setattr(stages, "transcribe_conversation", lambda *a, **k: None)
    # One recording part, nothing transcribed yet (10.22 reads it before choosing).
    monkeypatch.setattr(
        stages, "load_work", lambda *a, **k: Work(tracks=[], audio_parts=1, base_id=None)
    )
    stages.transcribe({"conversation_id": str(uuid.uuid4()), "providers": ["sarvam"]})
    stages.transcribe({"conversation_id": str(uuid.uuid4())})
    # The default chain when none is asked for (indic_worker is never built here).
    default = [p for p in stages.get_settings().asr_chain if p != "indic_worker"]
    assert seen == [["sarvam"], default]
    with pytest.raises(stages.PermanentError):
        stages.transcribe({"conversation_id": str(uuid.uuid4()), "providers": "sarvam"})
    with sessions() as db:
        assert db.scalars(select(Job)).all() == []
