"""Run again (plan 10.62): transcribe a meeting again with a chosen model as a new
version; the current version stays until a person chooses; compare two versions;
choose one, carrying line corrections over; run jobs wait behind every other job and
are not shown as the meeting's own processing. Synthetic text only."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.corrections import SegmentCorrection, correct
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript, is_current
from smriti_backend.jobs import Job, JobStatus
from smriti_backend.jobs.queue import PostgresJobQueue
from smriti_backend.pipeline.status import latest_jobs
from smriti_backend.runs.models import PipelineRun
from smriti_backend.runs.service import raw_written
from smriti_backend.settings import Settings, get_settings

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration

LINES = [(0, 4000, "hello team lets start"), (5000, 9000, "the budget is ready")]


def version(
    db: Session,
    cid: uuid.UUID,
    provider: str,
    lines: list[tuple[int, int, str]],
    at: datetime,
) -> tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    """A raw version and its diarized version with `lines` (one speaker)."""
    raw = Transcript(
        conversation_id=cid, kind=TranscriptKind.RAW_ASR, provider=provider, created_at=at
    )
    db.add(raw)
    db.flush()
    dia = Transcript(
        conversation_id=cid,
        kind=TranscriptKind.DIARIZED,
        derived_from_id=raw.id,
        provider=provider,
        created_at=at + timedelta(seconds=1),
    )
    db.add(dia)
    db.flush()
    ids = []
    for start, end, text in lines:
        seg = TranscriptSegment(
            conversation_id=cid,
            transcript_id=dia.id,
            source=TrackSource.MIC,
            speaker_label="Speaker 1",
            start_ms=start,
            end_ms=end,
            text=text,
        )
        db.add(seg)
        db.flush()
        ids.append(seg.id)
    return raw.id, dia.id, ids


def use(client: TestClient, **values: Any) -> None:  # noqa: ANN401
    settings: Settings = get_settings().model_copy(update=values)
    client.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]


@pytest.fixture
def world(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> dict[str, Any]:
    alice, bob, carol = make_actor("alice"), make_actor("bob"), make_actor("carol")
    now = datetime.now(UTC) - timedelta(hours=1)
    with sessions.begin() as db:
        c = Conversation(
            title="Synthetic",
            owner_id=alice.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=now,
        )
        db.add(c)
        db.flush()
        raw, dia, segs = version(db, c.id, "faster_whisper", LINES, now)
        db.add(
            ConversationAccess(
                conversation_id=c.id, user_id=bob.id, level=AccessLevel.VIEWER, granted_by=alice.id
            )
        )
        cid = c.id
    use(client, asr_providers=("faster_whisper",), asr_extra_providers=())
    return {
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "cid": cid,
        "raw": raw,
        "dia": dia,
        "segs": segs,
    }


def run(client: TestClient, who: Actor, cid: uuid.UUID, model: str = "faster_whisper") -> Any:  # noqa: ANN401
    return client.post(f"/conversations/{cid}/runs", json={"model": model}, headers=who.headers)


def test_current_version_follows_the_choice(
    world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as db:
        new_raw, new_dia, _ = version(db, world["cid"], "sarvam", LINES, datetime.now(UTC))
    with sessions() as db:
        assert current_transcript(db, world["cid"]).id == new_dia  # newest by default
    with sessions.begin() as db:
        db.get(Conversation, world["cid"]).current_transcript_id = world["raw"]
    with sessions() as db:
        assert current_transcript(db, world["cid"]).id == world["dia"]
        assert is_current(db, world["dia"]) and not is_current(db, new_dia)


def test_options_and_a_run_queues_a_new_version_that_waits(
    world: dict[str, Any], client: TestClient, sessions: sessionmaker[Session]
) -> None:
    cid = world["cid"]
    options = client.get(f"/conversations/{cid}/runs/options", headers=world["alice"].headers)
    assert options.status_code == 200
    body = options.json()
    assert body["blocked"] is None and body["downstream"]
    assert [m["provider"] for m in body["models"]] == ["faster_whisper"]

    r = run(client, world["alice"], cid)
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    with sessions() as db:
        [job] = db.scalars(select(Job).where(Job.stage == "transcribe")).all()
        assert job.payload["run_id"] == run_id
        assert job.payload["providers"] == ["faster_whisper"]
        assert job.payload["replaces"] == str(world["raw"])
        # The current version is pinned: the new one waits to be chosen.
        assert db.get(Conversation, cid).current_transcript_id == world["raw"]
        assert db.get(PipelineRun, uuid.UUID(run_id)).base_transcript_id == world["raw"]
        assert db.scalars(select(AuditLog).where(AuditLog.resource_type == "pipeline_run")).one()
        # Not shown as the meeting's own processing.
        owner = db.get(User, world["alice"].id)
        assert "transcribe" not in latest_jobs(db, owner, cid)
    versions = client.get(
        f"/conversations/{cid}/transcript-versions", headers=world["alice"].headers
    ).json()
    assert [p["run_id"] for p in versions["pending"]] == [run_id]
    assert versions["pending"][0]["state"] == "queued"
    # Once queued, not twice; the options say why.
    assert run(client, world["alice"], cid).status_code == 409
    assert client.get(f"/conversations/{cid}/runs/options", headers=world["alice"].headers).json()[
        "blocked"
    ]


def test_who_may_and_limits(
    world: dict[str, Any], client: TestClient, sessions: sessionmaker[Session]
) -> None:
    cid = world["cid"]
    assert run(client, world["bob"], cid).status_code == 403  # a viewer
    assert run(client, world["carol"], cid).status_code == 404  # no access
    assert run(client, world["alice"], cid, "sarvam").status_code == 422  # not selectable
    use(client, asr_providers=("faster_whisper",), run_again_per_user_per_hour=1)
    assert run(client, world["alice"], cid).status_code == 202
    with sessions.begin() as db:
        for job in db.scalars(select(Job)).all():
            job.transition(JobStatus.CANCELLED)
    r = run(client, world["alice"], cid)
    assert r.status_code == 429
    with sessions() as db:
        denied = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "pipeline_run", AuditLog.outcome == "denied"
            )
        ).all()
        assert len(denied) == 1


def test_a_run_never_keeps_a_version_without_the_added_audio(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    """30-Dec: part 1 was empty and separated, part 2 (126 minutes) only transcribed when
    Run again was pressed; the empty version must not be the one that stays (12.11)."""
    cid = world["cid"]
    with sessions.begin() as db:
        longer = Transcript(
            conversation_id=cid, kind=TranscriptKind.RAW_ASR, provider="x", audio_parts=2
        )
        db.add(longer)
        db.flush()
        longer_id = longer.id
        assert current_transcript(db, cid).id == world["dia"]
    assert run(client, world["alice"], cid).status_code == 202
    with sessions() as db:
        assert db.get(Conversation, cid).current_transcript_id == longer_id
        assert current_transcript(db, cid).id == longer_id


def test_written_versions_link_runs_and_others_become_current(
    world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid = world["cid"]
    with sessions.begin() as db:
        db.get(Conversation, cid).current_transcript_id = world["raw"]
        r = PipelineRun(
            conversation_id=cid,
            kind="transcribe",
            model="faster_whisper",
            base_transcript_id=world["raw"],
        )
        db.add(r)
        new = Transcript(conversation_id=cid, kind=TranscriptKind.RAW_ASR, provider="x")
        db.add(new)
        db.flush()
        raw_written(db, cid, new.id, r.id)
        assert r.result_transcript_id == new.id
        assert db.get(Conversation, cid).current_transcript_id == world["raw"]
        other = Transcript(conversation_id=cid, kind=TranscriptKind.RAW_ASR, provider="y")
        db.add(other)
        db.flush()
        raw_written(db, cid, other.id, None)  # more audio, a model chosen now
        assert db.get(Conversation, cid).current_transcript_id is None


def test_compare_carry_over_and_choose(
    world: dict[str, Any], client: TestClient, sessions: sessionmaker[Session]
) -> None:
    cid, alice = world["cid"], world["alice"]
    with sessions.begin() as db:
        db.get(Conversation, cid).current_transcript_id = world["raw"]
        new_raw, new_dia, new_segs = version(
            db,
            cid,
            "indic_worker",
            [
                (0, 4200, "hello team let us start"),
                (5000, 7000, "the budget"),
                (7000, 9000, "is ready"),
            ],
            datetime.now(UTC),
        )
        seg = db.get(TranscriptSegment, world["segs"][0])
        correct(db, seg, "Hello team, let's start.", alice.id)
        seg2 = db.get(TranscriptSegment, world["segs"][1])
        correct(db, seg2, "The budget is ready.", alice.id)

    listed = client.get(f"/conversations/{cid}/transcript-versions", headers=alice.headers).json()
    assert [v["current"] for v in listed["versions"]] == [False, True]
    assert listed["versions"][1]["corrections"] == 2
    assert listed["versions"][0]["model_label"] == "Indic-Transcribe"

    cmp = client.get(
        f"/conversations/{cid}/transcript-versions/compare",
        params={"a": str(world["dia"]), "b": str(new_raw)},
        headers=alice.headers,
    )
    assert cmp.status_code == 200
    rows = cmp.json()["rows"]
    assert len(rows) == 2
    assert len(rows[1]["a"]) == 1 and len(rows[1]["b"]) == 2
    assert rows[0]["a"][0]["text"] == "Hello team, let's start."  # corrections shown

    plan = client.get(
        f"/conversations/{cid}/transcript-versions/{new_raw}/carry-over", headers=alice.headers
    ).json()
    by = {p["segment_id"]: p for p in plan}
    first, second = by[str(world["segs"][0])], by[str(world["segs"][1])]
    assert first["target_segment_id"] == str(new_segs[0])
    assert second["target_segment_id"] is None and second["reason"]

    r = client.post(
        f"/conversations/{cid}/transcript-versions/{new_raw}/choose",
        json={"carry": [str(world["segs"][0])]},
        headers=alice.headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["carried"] == 1 and r.json()["action_points_kept"] is False
    with sessions() as db:
        assert db.get(Conversation, cid).current_transcript_id == new_raw
        assert current_transcript(db, cid).id == new_dia
        carried = db.scalars(
            select(SegmentCorrection).where(SegmentCorrection.segment_id == new_segs[0])
        ).one()
        assert carried.text == "Hello team, let's start."
        stages = {j.stage: j.payload for j in db.scalars(select(Job)).all()}
        assert stages["screen"]["keep_actions"] is False
        assert {"measure_levels", "identify_speakers"} <= set(stages)
        assert (
            db.scalars(select(AuditLog).where(AuditLog.resource_type == "current_transcript"))
            .one()
            .details["carried"]
            == 1
        )
    # While it is processed, choosing waits; an already current version is refused.
    again = client.post(
        f"/conversations/{cid}/transcript-versions/{world['dia']}/choose",
        json={},
        headers=alice.headers,
    )
    assert again.status_code == 409
    same = client.post(
        f"/conversations/{cid}/transcript-versions/{new_dia}/choose",
        json={},
        headers=alice.headers,
    )
    assert same.status_code == 409


def test_a_version_being_prepared_cannot_be_chosen(
    world: dict[str, Any], client: TestClient, sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as db:
        raw = Transcript(
            conversation_id=world["cid"], kind=TranscriptKind.RAW_ASR, provider="faster_whisper"
        )
        db.add(raw)
        db.flush()
        rid = raw.id
        db.get(Conversation, world["cid"]).current_transcript_id = world["raw"]
    r = client.post(
        f"/conversations/{world['cid']}/transcript-versions/{rid}/choose",
        json={},
        headers=world["alice"].headers,
    )
    assert r.status_code == 409 and "prepared" in r.json()["detail"]


def test_run_jobs_wait_behind_every_other_job(sessions: sessionmaker[Session]) -> None:
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    queue.enqueue("noop", {"run_id": str(uuid.uuid4())})
    later = queue.enqueue("noop", {})
    claimed = queue.claim_next()
    assert claimed is not None and claimed.id == later
