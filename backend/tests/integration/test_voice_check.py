"""Start-up voice checks (10.40-10.42): the enrollment report and the one-time re-record
notice, the matching report before and after re-running matching, and one meeting's
speakers re-identified with its saved count. Synthetic people and meetings only."""

import json
import logging
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue
from smriti_backend.notifications.models import Notification
from smriti_backend.ops import voice_check
from smriti_backend.orgs.config import operator
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id.enrollment_admin import record_event
from smriti_backend.speaker_id.models import (
    SpeakerSuggestion,
    SuggestionStatus,
    VoiceEnrollment,
    VoiceEventKind,
)
from smriti_backend.storage import LocalFileStorage

from .conftest import MakeActor
from .test_speaker_id import (  # noqa: F401 (fixtures)
    identify,
    storage,
    voiceprint_key,
    world,
    writer,
)

pytestmark = pytest.mark.integration
TODAY = datetime.now(UTC).date()


def _queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)


def test_enrollment_report_counts_too_short_failures_and_the_notice_goes_once(
    make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    short, fixed, deleted, fine = (make_actor(n) for n in ("short", "fixed", "gone", "fine"))
    with sessions.begin() as db:
        # Three too-short attempts by one person, then nothing accepted.
        for _ in range(3):
            record_event(db, short.id, VoiceEventKind.NEEDS_RE_RECORDING, quality="too_short")
        # Too short once, then accepted: has a voiceprint, no notice.
        record_event(db, fixed.id, VoiceEventKind.NEEDS_RE_RECORDING, quality="too_short")
        record_event(db, fixed.id, VoiceEventKind.ENROLLED, quality="accepted")
        # Failed, and deleted (a voiceprint from before): never asked again.
        record_event(db, deleted.id, VoiceEventKind.NEEDS_RE_RECORDING, quality="too_short")
        record_event(db, deleted.id, VoiceEventKind.DELETED)
        record_event(db, fine.id, VoiceEventKind.ENROLLED, quality="accepted")
        db.add(
            VoiceEnrollment(
                user_id=short.id,
                content_type="audio/webm",
                consent_version="t",
                consent_at=datetime.now(UTC),
                status="failed",
                quality="too_short",
                seconds=24.6,
            )
        )
    with sessions.begin() as db:
        report = voice_check.enrollment_report(db, operator(db).id, get_settings())
    assert report["failed_too_short"] == 5
    assert report["people_with_too_short"] == 3
    assert report["people_too_short_then_accepted"] == 1
    assert report["people_never_accepted"] == 2  # short and gone
    assert report["too_short_speech_seconds"]["n"] == 1
    assert report["too_short_speech_seconds"]["under_26"] == 1
    assert report["live_since"] is not None
    json.dumps(report)  # numbers only, loggable

    with sessions.begin() as db:
        assert voice_check.rerecord_recipients(db) == [short.id]
        outcome = voice_check.send_rerecord_notice(db)
    assert outcome == {"status": "sent", "recipients": 1, "sent": 1}
    with sessions.begin() as db:
        assert voice_check.send_rerecord_notice(db) == {"status": "already done"}
        sent = db.scalars(
            select(Notification).where(Notification.kind == voice_check.NOTICE_KIND)
        ).all()
    assert [n.user_id for n in sent] == [short.id]
    assert sent[0].payload["message"] == (
        "We fixed a problem with long voice recordings. Please record your voice again on My voice."
    )


def test_matching_report_and_the_rerun_once(
    world: dict[str, Any],  # noqa: F811
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,  # noqa: F811
) -> None:
    cid = world["cid"]
    settings = get_settings()
    with sessions.begin() as db:
        org = operator(db).id
        before = voice_check.matching_report(db, org, TODAY, settings)
    assert before["meetings_since"] >= 1 and before["meetings_matched"] == 0
    assert (
        before["enrolled_accepted"] == 2 and before["threshold"] == settings.speaker_match_threshold
    )

    identify(sessions, storage, cid)
    with sessions.begin() as db:
        s = db.scalars(
            select(SpeakerSuggestion).where(SpeakerSuggestion.conversation_id == cid)
        ).first()
        assert s is not None
        s.status = SuggestionStatus.REJECTED
    with sessions.begin() as db:
        report = voice_check.matching_report(db, org, TODAY, settings)
    assert report["meetings_matched"] == 1
    assert report["speakers"] == report["suggested"] + sum(report["unknown_by_reason"].values())
    assert report["rejected"] == 1 and report["confirmed"] == 0
    json.dumps(report)

    queue = _queue(sessions)
    with sessions.begin() as db:
        first = voice_check.rerun_matching(db, queue, org, TODAY, settings)
    assert first["status"] == "queued" and len(first["jobs"]) == 1
    with sessions.begin() as db:
        assert (
            voice_check.rerun_matching(db, queue, org, TODAY, settings)["status"] == "already done"
        )
        job = db.get(Job, first["jobs"][0])
        assert job is not None and job.stage == "identify_speakers"
        assert job.payload == {"conversation_id": str(cid)}


def test_a_meeting_is_reidentified_with_its_saved_count_once_as_a_target(
    world: dict[str, Any],  # noqa: F811
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,  # noqa: F811
) -> None:
    cid = world["cid"]
    identify(sessions, storage, cid)
    queue = _queue(sessions)
    with sessions.begin() as db:
        assert voice_check.reidentify_with_saved_count(db, queue, cid)["status"].startswith(
            "no speaker count"
        )
        db.get(Conversation, cid).expected_speakers = 19  # type: ignore[union-attr]
        record(
            db,
            actor_id=world["owner"].id,
            action=AuditAction.EDIT,
            resource_type="expected_speakers",
            resource_id=cid,
            details={"from": None, "to": 19},
        )
    with sessions.begin() as db:
        before = voice_check.meeting_speakers(db, cid)
    assert before["expected_speakers"] == 19 and before["reidentify_since_saved"] == []
    assert before["speakers_found"] == len(before["per_speaker"]) >= 2
    assert all(
        isinstance(s["lines"], int) and s["label"].startswith(("Speaker", "Me"))
        for s in before["per_speaker"]
    )
    assert sum(1 for s in before["per_speaker"] if s["clean_seconds"] is not None) >= 1
    json.dumps(before)

    with sessions.begin() as db:
        outcome = voice_check.reidentify_with_saved_count(db, queue, cid)
    assert outcome["status"] == "queued" and outcome["num_speakers"] == 19
    with sessions.begin() as db:
        job = db.get(Job, outcome["job"])
        assert job is not None and job.stage == "diarize"
        assert job.payload["reidentify"]["num_speakers"] == 19
        # Not twice: it has run (been queued) since the count was saved.
        again = voice_check.reidentify_with_saved_count(db, queue, cid)
        assert again["status"].startswith("re-identify already ran")
        assert voice_check.meeting_speakers(db, cid)["reidentify_since_saved"] == [
            {"num_speakers": 19, "status": "pending"}
        ]


def test_run_voice_check_logs_numbers_only_and_waits_for_the_work(
    world: dict[str, Any],  # noqa: F811
    sessions: sessionmaker[Session],
    caplog: pytest.LogCaptureFixture,
) -> None:
    cid = world["cid"]
    with sessions.begin() as db:
        conversation = db.get(Conversation, cid)
        assert conversation is not None
        title, conversation.expected_speakers = conversation.title, 19
    settings = get_settings().model_copy(
        update={
            "ops_voice_rerecord_notice": True,
            "ops_rerun_voice_matching_since": TODAY,
            "ops_reidentify_meeting": title,
        }
    )
    queue = _queue(sessions)

    # Stand-in for the worker: every queued job finishes at the first wait.
    def finish(_: float) -> None:
        with sessions.begin() as db:
            for job in db.scalars(select(Job).where(Job.status == JobStatus.PENDING)):
                job.transition(JobStatus.RUNNING)
                job.transition(JobStatus.SUCCEEDED)

    import smriti_backend.ops.voice_check as module

    module_sleep = module.time.sleep
    module.time.sleep = finish  # type: ignore[assignment]
    try:
        with caplog.at_level(logging.INFO, logger="smriti_backend.ops.voice_check"):
            voice_check.run_voice_check(sessions, queue, settings, poll_seconds=1)
    finally:
        module.time.sleep = module_sleep  # type: ignore[assignment]
    lines = [r.getMessage() for r in caplog.records]
    tags = [line.split(" {")[0] for line in lines]
    assert tags[:2] == ["VOICE ENROLLMENT REPORT", "VOICE RERECORD NOTICE"]
    assert "VOICE MATCHING RERUN" in tags and tags[-1] == "VOICE MATCHING REPORT"
    assert any(line.startswith("MEETING SPEAKERS") and '"phase":"after"' in line for line in lines)
    text = "\n".join(lines)
    assert title not in text and str(cid) not in text  # numbers only: no titles, no ids
    for name in ("asha", "ravi", "owner"):
        assert name not in text
