"""Re-transcribe fallback meetings with Sarvam (plan 4.11): the owner or an admin,
one meeting or many; only when Sarvam is configured and allowed for the meeting
(rule 1); a new raw version via the existing flow (a transcribe job with
`replaces` and `providers: ["sarvam"]`); every request audited. The status page
counts fallback meetings and shows the credit meter."""

import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.asr_usage import ProviderUsageDay
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    Transcript,
    TranscriptKind,
)
from smriti_backend.jobs import Job, JobStatus
from smriti_backend.settings import Settings, get_settings

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration


def meeting(
    sessions: sessionmaker[Session], owner: Actor, reason: str | None
) -> tuple[uuid.UUID, uuid.UUID]:
    with sessions.begin() as db:
        c = Conversation(
            title="Synthetic",
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )
        db.add(c)
        db.flush()
        t = Transcript(
            conversation_id=c.id,
            kind=TranscriptKind.RAW_ASR,
            provider="faster_whisper" if reason else "sarvam",
            fallback_reason=reason,
        )
        db.add(t)
        db.flush()
        return c.id, t.id


def use(client: TestClient, **values: Any) -> None:  # noqa: ANN401
    settings: Settings = get_settings().model_copy(update=values)
    client.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]


@pytest.fixture
def world(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> dict[str, Any]:
    alice, bob, carol = make_actor("alice"), make_actor("bob"), make_actor("carol")
    root = make_actor("root", Role.ADMIN)
    fallback, raw = meeting(sessions, alice, "credits_exhausted")
    other, _ = meeting(sessions, alice, "outage")
    fine, _ = meeting(sessions, alice, None)
    with sessions.begin() as db:
        db.add(
            ConversationAccess(
                conversation_id=fallback,
                user_id=bob.id,
                level=AccessLevel.VIEWER,
                granted_by=alice.id,
            )
        )
    use(
        client,
        environment="development",
        asr_providers=("sarvam", "faster_whisper"),
        cloud_allowed_recordings=frozenset({fallback, fine}),
    )
    return {
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "root": root,
        "fallback": fallback,
        "raw": raw,
        "other": other,
        "fine": fine,
    }


def post(client: TestClient, who: Actor, cid: uuid.UUID) -> Any:  # noqa: ANN401
    return client.post(
        f"/conversations/{cid}/retranscribe", json={"provider": "sarvam"}, headers=who.headers
    )


def test_owner_queues_a_new_raw_version_with_sarvam_only(
    world: dict[str, Any], client: TestClient, sessions: sessionmaker[Session]
) -> None:
    r = post(client, world["alice"], world["fallback"])
    assert r.status_code == 200 and r.json()["queued"] is True
    with sessions() as db:
        [job] = db.scalars(select(Job).where(Job.stage == "transcribe")).all()
        assert job.payload == {
            "conversation_id": str(world["fallback"]),
            "replaces": str(world["raw"]),
            "providers": ["sarvam"],
        }
        assert job.status == JobStatus.PENDING
        assert db.scalars(select(AuditLog).where(AuditLog.resource_type == "retranscription")).one()
    # Once queued, not twice.
    again = post(client, world["alice"], world["fallback"])
    assert again.status_code == 409 and "already" in again.json()["detail"]


def test_who_may_and_why_not(world: dict[str, Any], client: TestClient) -> None:
    assert post(client, world["bob"], world["fallback"]).status_code == 403  # a viewer
    assert post(client, world["carol"], world["fallback"]).status_code == 404  # no access
    assert post(client, world["alice"], uuid.uuid4()).status_code == 404
    r = post(client, world["alice"], world["other"])
    assert r.status_code == 409
    assert r.json()["detail"] == "not in the organization's cloud allow-list"
    # An admin may, without any access to the meeting's content.
    assert post(client, world["root"], world["fallback"]).status_code == 200
    use(client, environment="production", asr_providers=("faster_whisper",))
    assert (
        post(client, world["alice"], world["fine"])
        .json()["detail"]
        .startswith("Sarvam is not configured")
    )


def test_bulk_and_the_fallback_list(
    world: dict[str, Any], client: TestClient, sessions: sessionmaker[Session]
) -> None:
    h = world["root"].headers
    assert client.get("/admin/fallback-meetings", headers=world["alice"].headers).status_code == 403
    listed = client.get("/admin/fallback-meetings", headers=h).json()
    assert {m["conversation_id"] for m in listed} == {str(world["fallback"]), str(world["other"])}
    assert {m["conversation_id"]: m["allowed_for_cloud"] for m in listed}[str(world["fallback"])]
    queued = client.post("/admin/retranscribe", json={"conversation_ids": None}, headers=h)
    out = {r["conversation_id"]: r for r in queued.json()}
    assert out[str(world["fallback"])]["queued"] is True
    assert out[str(world["other"])] == {
        "conversation_id": str(world["other"]),
        "queued": False,
        "job_id": None,
        "reason": "not in the organization's cloud allow-list",
    }
    with sessions() as db:
        assert len(db.scalars(select(Job).where(Job.stage == "transcribe")).all()) == 1


def test_status_counts_fallbacks_and_shows_the_meter(
    world: dict[str, Any], client: TestClient, sessions: sessionmaker[Session]
) -> None:
    use(
        client,
        environment="development",
        asr_providers=("sarvam", "faster_whisper"),
        sarvam_monthly_budget_hours=10.0,
    )
    with sessions.begin() as db:
        db.add(ProviderUsageDay(provider="sarvam", day=date.today(), seconds=7200, requests=3))
    asr = client.get("/admin/status", headers=world["root"].headers).json()["asr"]
    assert asr["chain"] == ["sarvam", "faster_whisper"]
    assert asr["fallback_meetings"] == 2
    assert asr["sarvam_month_hours"] == 2.0 and asr["sarvam_budget_percent"] == 20.0
    # Which recognizer the recent meetings got (10.28): each meeting's newest raw version.
    assert asr["recent"] == {
        "days": 14,
        "meetings": 3,
        "providers": {"faster_whisper": 2, "sarvam": 1},
        "fallback_reasons": {"credits_exhausted": 1, "outage": 1},
    }
    status = client.get("/admin/status", headers=world["root"].headers).json()
    assert status["providers"]["asr"] == "sarvam,faster_whisper"


def test_the_meeting_page_says_who_transcribed_it(
    world: dict[str, Any], client: TestClient
) -> None:
    body = client.get(f"/conversations/{world['fallback']}", headers=world["alice"].headers).json()
    assert (body["transcribed_with"], body["transcription_fallback"]) == (
        "faster_whisper",
        "credits_exhausted",
    )
    body = client.get(f"/conversations/{world['fine']}", headers=world["alice"].headers).json()
    assert (body["transcribed_with"], body["transcription_fallback"]) == ("sarvam", None)
