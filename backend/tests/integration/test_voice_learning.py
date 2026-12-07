"""Learning from every meeting (plan 10.38): a confirmation refines a voiceprint only
from clean speech and only a little, every voiceprint is versioned and the person can
roll it back, a wrong suggestion raises the bar for that person or pair, and the
weekly recalibration sets the organization's threshold from people's confirmations.
Synthetic tones and meetings only."""

import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.conversations.levels import SegmentLevel
from smriti_backend.jobs import Job
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id import crypto, learning
from smriti_backend.speaker_id.calibration import (
    STAGE,
    ensure_weekly_job,
    examples,
    recalibrate_all,
)
from smriti_backend.speaker_id.matching import rules_for
from smriti_backend.speaker_id.models import (
    SpeakerNegativeExample,
    VoiceCalibration,
    VoiceChange,
    VoiceProfile,
    VoiceProfileUpdate,
    VoiceProfileVersion,
)
from smriti_backend.speaker_id.negatives import learned_bars
from smriti_backend.storage import LocalFileStorage
from smriti_worker import speakers as worker_speakers

from . import test_speaker_id as base
from .conftest import Actor

# The speaker-identification test world: fixtures shared by name.
storage, world, writer, voiceprint_key = base.storage, base.world, base.writer, base.voiceprint_key
ToneExtractor, identify = base.ToneExtractor, base.identify

pytestmark = pytest.mark.integration

# Asha's enrollment sounds a little different from her voice in the meeting (200 Hz
# = [1, 0, 0] for the fake model): close enough to learn from, so the mix shows.
ANCHOR = [0.8, 0.6, 0.0]


def re_enroll(sessions: sessionmaker[Session], actor: Actor, vector: list[float]) -> None:
    """Asha's voiceprint as a fresh enrollment (version 1) with `vector` as anchor."""
    s = get_settings()
    with sessions.begin() as db:
        profile = db.get(VoiceProfile, actor.id)
        assert profile is not None
        blob = crypto.encrypt_vector(vector, actor.id, s)
        profile.embedding_encrypted = profile.anchor_encrypted = blob
        learning.record_version(db, profile, VoiceChange.ENROLLED, first=True)


def name(client: TestClient, actor: Actor, cid: uuid.UUID, label: str, who: Actor) -> None:
    r = client.post(
        f"/conversations/{cid}/speakers/{label}/name",
        json={"user_id": str(who.id)},
        headers=actor.headers,
    )
    assert r.status_code == 200, r.text


def learn(sessions: sessionmaker[Session], storage: LocalFileStorage, cid: uuid.UUID,
          who: Actor, taught_by: Actor | None = None) -> bool:  # fmt: skip
    return worker_speakers.learn_voice(
        cid, "Speaker 1", who.id, sessions, storage, get_settings(), ToneExtractor(),  # type: ignore[arg-type]
        taught_by.id if taught_by else None,
    )  # fmt: skip


def test_a_confirmation_refines_the_voiceprint_a_little_and_makes_a_version(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid, asha, editor = world["cid"], world["asha"], world["editor"]
    re_enroll(sessions, asha, ANCHOR)
    name(client, editor, cid, "Speaker 1", asha)

    assert learn(sessions, storage, cid, asha, editor)

    s = get_settings()
    with sessions() as db:
        profile = db.get(VoiceProfile, asha.id)
        assert profile is not None and (profile.version, profile.samples) == (2, 2)
        # 18 s of clean speech (two 9 s lines), under the cap: one meeting = 20%.
        assert profile.learned_weight == pytest.approx(18.0)
        now = crypto.decrypt_vector(profile.embedding_encrypted, asha.id, s)
        expected = learning.combine(ANCHOR, [18.0, 0.0, 0.0], 18.0, 18.0, s)
        assert now == pytest.approx(expected, abs=1e-5)
        assert learning.cosine(now, ANCHOR) > 0.95  # the enrollment holds it in place
        update = db.scalars(select(VoiceProfileUpdate)).one()
        assert (update.applied, update.version, update.taught_by) == (True, 2, editor.id)
        assert update.seconds == pytest.approx(18.0) and update.weight == pytest.approx(18.0)
        versions = db.scalars(
            select(VoiceProfileVersion).order_by(VoiceProfileVersion.version)
        ).all()
        assert [(v.version, v.change, v.actor_id) for v in versions] == [
            (1, "enrolled", None),
            (2, "learned", editor.id),
        ]
        audit = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "voice_profile", AuditLog.resource_id == str(asha.id)
            )
        ).all()
        learned = [a.details for a in audit if a.details.get("learned_from") == str(cid)]
        assert learned and learned[0]["applied"] is True and "score" in learned[0]


def test_only_clean_speech_teaches(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid, asha, owner, segs = world["cid"], world["asha"], world["owner"], world["segs"]
    with sessions.begin() as db:  # both of Speaker 1's lines are faint
        for sid in (segs[0], segs[2]):
            db.add(SegmentLevel(segment_id=sid, conversation_id=cid, level_dbfs=-55.0))
    name(client, owner, cid, "Speaker 1", asha)

    assert not learn(sessions, storage, cid, asha, owner)
    assert not learn(sessions, storage, cid, asha, owner)  # once per meeting and speaker
    with sessions() as db:
        assert db.get(VoiceProfile, asha.id).samples == 1  # type: ignore[union-attr]
        update = db.scalars(select(VoiceProfileUpdate)).one()
        assert (update.applied, update.reason, update.seconds) == (
            False,
            "not_enough_speech",
            0.0,
        )
    me = client.get("/me/voice", headers=asha.headers).json()
    assert me["learned_meetings"] == 0


def test_the_person_sees_versions_and_rolls_back(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid, asha, owner = world["cid"], world["asha"], world["owner"]
    re_enroll(sessions, asha, ANCHOR)
    name(client, owner, cid, "Speaker 1", asha)
    assert learn(sessions, storage, cid, asha, owner)

    listed = client.get("/me/voice/versions", headers=asha.headers)
    assert listed.status_code == 200
    assert [(v["version"], v["change"], v["current"]) for v in listed.json()] == [
        (2, "learned", True),
        (1, "enrolled", False),
    ]
    assert "embedding" not in listed.text and str(cid) not in listed.text  # numbers only
    # Somebody else's versions are never reachable: always my own.
    assert client.get("/me/voice/versions", headers=owner.headers).json() == []

    assert (
        client.post("/me/voice/rollback", json={"version": 9}, headers=asha.headers).status_code
        == 422
    )
    rolled = client.post("/me/voice/rollback", json={"version": 1}, headers=asha.headers)
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["version"] == 3
    s = get_settings()
    with sessions() as db:
        profile = db.get(VoiceProfile, asha.id)
        assert profile is not None and profile.samples == 1 and profile.learned_weight == 0
        now = crypto.decrypt_vector(profile.embedding_encrypted, asha.id, s)
        assert now == pytest.approx(ANCHOR, abs=1e-6)
        newest = db.scalars(
            select(VoiceProfileVersion).where(VoiceProfileVersion.version == 3)
        ).one()
        assert (newest.change, newest.restored_version, newest.actor_id) == (
            "rolled_back",
            1,
            asha.id,
        )
        assert db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "voice_profile",
                AuditLog.details["rollback"]["to"].as_integer() == 1,
            )
        ).one()
    # Deleting my voiceprint deletes its versions too.
    assert client.delete("/me/voice", headers=asha.headers).status_code == 200
    with sessions() as db:
        assert not db.scalars(
            select(VoiceProfileVersion).where(VoiceProfileVersion.user_id == asha.id)
        ).all()


def test_a_wrong_suggestion_raises_the_bar_for_that_person(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid, asha, owner = world["cid"], world["asha"], world["owner"]
    assert identify(sessions, storage, cid) == 1  # Speaker 1 -> Asha (score 1.0)
    r = client.post(
        f"/conversations/{cid}/speakers/Speaker 1/suggestion",
        json={"decision": "reject"},
        headers=owner.headers,
    )
    assert r.status_code == 200, r.text
    s = get_settings()
    with sessions() as db:
        row = db.scalars(select(SpeakerNegativeExample)).one()
        assert (row.kind, row.suggested_user_id, row.actual_user_id, row.created_by) == (
            "rejected",
            asha.id,
            None,
            owner.id,
        )
        people, pairs = learned_bars(db, row.organization_id, s)
        assert people == {asha.id: s.voice_negative_max_threshold} and pairs == {}
        rules = rules_for(db, cid, "attendees", s)
        assert rules.threshold_of(asha.id) == s.voice_negative_max_threshold
        assert rules.threshold_of(world["ravi"].id) == rules.threshold
        audit = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "speaker", AuditLog.resource_id == str(cid)
            )
        ).all()
        assert any(a.details.get("negative_example") == "rejected" for a in audit)


def test_naming_someone_else_widens_the_margin_for_the_pair(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid, asha, ravi, owner = world["cid"], world["asha"], world["ravi"], world["owner"]
    identify(sessions, storage, cid)
    name(client, owner, cid, "Speaker 1", ravi)
    s = get_settings()
    with sessions() as db:
        org = db.scalars(select(SpeakerNegativeExample.organization_id)).one()
        people, pairs = learned_bars(db, org, s)
        # Ravi was not compared (not an attendee): the base margin plus a step.
        assert people == {}
        assert pairs == {
            frozenset((asha.id, ravi.id)): pytest.approx(
                s.speaker_match_margin + s.voice_negative_step
            )
        }


def test_weekly_recalibration_sets_the_threshold_from_confirmations(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VOICE_CALIBRATION_MIN_EXAMPLES", "2")
    get_settings.cache_clear()
    s = get_settings()
    cid, asha, owner = world["cid"], world["asha"], world["owner"]
    identify(sessions, storage, cid)
    # Speaker 1 was Asha (right); Speaker 3, whose best guess was Asha, nobody knows.
    accepted = client.post(
        f"/conversations/{cid}/speakers/Speaker 1/suggestion",
        json={"decision": "accept"},
        headers=owner.headers,
    )
    assert accepted.status_code == 200
    assert (
        client.post(
            f"/conversations/{cid}/speakers/Speaker 3/unknown", headers=owner.headers
        ).status_code
        == 200
    )

    with sessions.begin() as db:
        org = db.get(VoiceProfile, asha.id).organization_id  # type: ignore[union-attr]
        found = sorted((e.speaker[1], e.correct) for e in examples(db, org, s))
        assert found == [("Speaker 1", True), ("Speaker 3", False)]
        week = "2026-W50"
        rows = recalibrate_all(db, s, week)
        assert recalibrate_all(db, s, week) == []  # once per week
    row = next(r for r in rows if r.organization_id == org)
    assert (row.examples, row.correct, row.applied, row.note) == (2, 1, True, "ok")
    # Asha's right match scored 1.0, the wrong guess 0: any threshold in range is
    # 100% precise, so the lowest allowed one is chosen, with full coverage.
    assert row.threshold == s.voice_calibration_min_threshold
    assert (row.precision, row.coverage) == (1.0, 1.0)
    with sessions() as db:
        assert rules_for(db, cid, "attendees", s).threshold == row.threshold
        assert rules_for(db, cid, "organization", s).threshold == pytest.approx(
            row.threshold + s.speaker_match_threshold_no_attendees - s.speaker_match_threshold
        )
        assert db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "voice_calibration")
        ).all()
        assert db.scalars(select(VoiceCalibration)).all()


def test_the_recalibration_is_queued_once_a_week(sessions: sessionmaker[Session]) -> None:
    from smriti_backend.jobs import get_job_queue

    with sessions.begin() as db:
        assert ensure_weekly_job(db, get_job_queue(), date(2026, 12, 7))
    with sessions.begin() as db:
        assert not ensure_weekly_job(db, get_job_queue(), date(2026, 12, 13))  # same week
        assert ensure_weekly_job(db, get_job_queue(), date(2026, 12, 14))
    with sessions() as db:
        weeks = sorted(j.payload["week"] for j in db.scalars(select(Job).where(Job.stage == STAGE)))
        assert weeks == ["2026-W50", "2026-W51"]
