"""Voice enrollment visibility (10.12 follow-up): quality checks with a reason to
re-record, the admin "Voice enrollment" page and reminders (the person's
organization only), admin notifications and the daily summary, the dashboard count,
and no endpoint ever returning audio or a voiceprint. Synthetic audio only."""

import base64
import io
import uuid
import wave
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.auth.service import create_local_user
from smriti_backend.jobs import Job
from smriti_backend.notifications.models import Notification
from smriti_backend.orgs.models import Organization
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id import enrollment_admin, voice_api
from smriti_backend.speaker_id.models import (
    VoiceEnrollment,
    VoiceEnrollmentEvent,
    VoiceProfile,
)
from smriti_backend.storage import LocalFileStorage
from smriti_worker import speakers as worker_speakers

from .conftest import PASSWORD, Actor, MakeActor

pytestmark = pytest.mark.integration

RATE = 16_000
KEY = base64.b64encode(bytes(range(32))).decode()
# A voiceprint nobody could mistake for anything else in a response.
VECTOR = [0.123456789, 0.987654321, 0.555555555]


class FixedExtractor:
    model_name = "fake:fixed"

    def embed(self, pcm: np.ndarray) -> list[float] | None:
        return list(VECTOR) if len(pcm) else None


def by_level(pcm: np.ndarray) -> list[tuple[int, int]]:
    """A voice detector for synthetic audio: 50 ms frames louder than 4000 RMS."""
    frame = RATE // 20
    spans: list[tuple[int, int]] = []
    for i in range(0, len(pcm) - frame + 1, frame):
        if np.sqrt(np.mean(pcm[i : i + frame].astype("float64") ** 2)) > 4000:
            if spans and spans[-1][1] == i:
                spans[-1] = (spans[-1][0], i + frame)
            else:
                spans.append((i, i + frame))
    return spans


def recording(words: int, gap_noise: float, amplitude: float = 8000) -> bytes:
    """One-second "words" (a tone) with 0.4 s pauses of background noise, as WAV."""
    rng = np.random.default_rng(1)
    t = np.arange(RATE) / RATE
    word = (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.int16)
    parts = []
    for _ in range(words):
        parts += [word, (gap_noise * rng.uniform(-1, 1, int(0.4 * RATE))).astype(np.int16)]
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.concatenate(parts).tobytes())
    return out.getvalue()


CLEAR = recording(8, 30)
NOISY = recording(8, 4000)


@pytest.fixture(autouse=True)
def voiceprint_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICEPRINT_KEY", KEY)
    monkeypatch.setenv("VOICE_ENROLL_MIN_SPEECH_SECONDS", "5")
    get_settings.cache_clear()


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> LocalFileStorage:
    store = LocalFileStorage(tmp_path / "storage")
    monkeypatch.setattr(voice_api, "get_storage", lambda: store)
    return store


def login(client: TestClient, username: str, user_id: uuid.UUID) -> Actor:
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    tokens = r.json()
    return Actor(
        id=user_id,
        username=username,
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
        refresh_token=tokens["refresh_token"],
    )


@pytest.fixture
def world(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> dict[str, Any]:
    people = {n: make_actor(n) for n in ("asha", "bilal", "carol", "dev")}
    people["root"] = make_actor("root", Role.ADMIN)
    with sessions.begin() as db:
        acme = Organization(slug="acme", name="Acme")
        db.add(acme)
        db.flush()
        ids = {
            n: create_local_user(
                db, username=n, password=PASSWORD, role=role, organization_id=acme.id
            ).id
            for n, role in (("acme.admin", Role.ADMIN), ("mallory", Role.MEMBER))
        }
        acme_id = acme.id
    people["acme_admin"] = login(client, "acme.admin", ids["acme.admin"])
    people["mallory"] = login(client, "mallory", ids["mallory"])
    return {**people, "acme": acme_id}


def enroll(
    client: TestClient,
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    person: Actor,
    audio: bytes,
    kind: str = "replace",
) -> str:
    version = client.get("/me/voice/consent", headers=person.headers).json()["version"]
    r = client.post(
        "/me/voice/enrollment",
        files={"file": ("v.wav", audio, "audio/wav")},
        data={"consent_version": version, "agree": "true", "kind": kind},
        headers=person.headers,
    )
    assert r.status_code == 202, r.text
    with sessions() as db:
        row = db.scalars(
            select(VoiceEnrollment)
            .where(VoiceEnrollment.user_id == person.id)
            .order_by(VoiceEnrollment.created_at.desc())
        ).first()
        assert row is not None
        eid = row.id
    return worker_speakers.enroll_voice(
        eid, sessions, storage, get_settings(), FixedExtractor(), detect=by_level
    ).value  # type: ignore[arg-type]


def notes(sessions: sessionmaker[Session], user: Actor, kind: str) -> list[dict[str, Any]]:
    with sessions() as db:
        return [
            n.payload
            for n in db.scalars(
                select(Notification)
                .where(Notification.user_id == user.id, Notification.kind == kind)
                .order_by(Notification.created_at)
            )
        ]


# --- quality checks ---------------------------------------------------------------


def test_a_clear_recording_is_accepted_and_a_noisy_one_gets_a_reason(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    asha, bilal = world["asha"], world["bilal"]
    assert enroll(client, sessions, storage, asha, CLEAR) == "done"
    last = client.get("/me/voice", headers=asha.headers).json()["last_enrollment"]
    assert last["quality"] == "accepted" and last["error"] is None
    assert last["quality_metrics"]["speech_seconds"] == 8.0
    assert last["quality_metrics"]["snr_db"] > 15

    assert enroll(client, sessions, storage, bilal, NOISY) == "failed"
    mine = client.get("/me/voice", headers=bilal.headers).json()
    assert mine["enrolled"] is False
    assert mine["last_enrollment"]["quality"] == "too_noisy"
    assert mine["last_enrollment"]["error"].startswith("Too noisy")
    with sessions() as db:
        rows = db.scalars(select(VoiceEnrollment)).all()
        assert all(r.storage_key is None for r in rows)  # every recording deleted
        assert db.get(VoiceProfile, bilal.id) is None
    assert list(storage._root.rglob("*.bin")) == []


# --- notifications ----------------------------------------------------------------


def test_admins_of_the_organization_hear_of_each_enrollment_and_re_recording(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    asha, root = world["asha"], world["root"]
    enroll(client, sessions, storage, asha, CLEAR)
    enroll(client, sessions, storage, asha, CLEAR, kind="add")
    enroll(client, sessions, storage, asha, CLEAR)
    enroll(client, sessions, storage, world["bilal"], NOISY)  # failed: daily summary only
    got = notes(sessions, root, enrollment_admin.NOTIFY_KIND)
    assert [n["event"] for n in got] == ["enrolled", "device_added", "re_recorded"]
    assert got[0] == {
        "user_id": str(asha.id),
        "display_name": "asha",
        "event": "enrolled",
        "quality": "accepted",
    }
    assert notes(sessions, world["acme_admin"], enrollment_admin.NOTIFY_KIND) == []
    assert notes(sessions, asha, enrollment_admin.NOTIFY_KIND) == []


def test_the_daily_summary_counts_yesterday_once_per_organization(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    tz = ZoneInfo("Asia/Kolkata")
    today = datetime.now(tz).date()
    enroll(client, sessions, storage, world["asha"], CLEAR)
    enroll(client, sessions, storage, world["carol"], CLEAR)
    enroll(client, sessions, storage, world["bilal"], NOISY)
    assert client.delete("/me/voice", headers=world["carol"].headers).status_code == 200
    yesterday_noon = datetime.combine(today - timedelta(days=1), datetime.min.time(), tz) + (
        timedelta(hours=12)
    )
    with sessions.begin() as db:
        db.execute(update(VoiceEnrollmentEvent).values(created_at=yesterday_noon))
        assert enrollment_admin.ensure_daily_digest(db, _queue(), today) is True
        assert enrollment_admin.ensure_daily_digest(db, _queue(), today) is False
        assert db.scalars(select(Job).where(Job.stage == "voice_enrollment_digest")).one()
    with sessions.begin() as db:
        assert enrollment_admin.send_digest(db, today, tz) == 1  # Acme: nothing happened
    with sessions.begin() as db:
        assert enrollment_admin.send_digest(db, today, tz) == 0  # once
    [summary] = notes(sessions, world["root"], enrollment_admin.DIGEST_KIND)
    assert summary == {
        "day": (today - timedelta(days=1)).isoformat(),
        "new_enrollments": 2,
        "re_recordings": 0,
        "needs_re_recording": 1,
        "deletions": 1,
    }
    assert notes(sessions, world["acme_admin"], enrollment_admin.DIGEST_KIND) == []


def _queue() -> Any:  # noqa: ANN401
    from smriti_backend.jobs import get_job_queue

    return get_job_queue()


# --- the admin page ---------------------------------------------------------------


def test_the_admin_page_shows_status_per_person_in_the_organization_only(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    enroll(client, sessions, storage, world["asha"], CLEAR)
    enroll(client, sessions, storage, world["asha"], CLEAR, kind="add")
    enroll(client, sessions, storage, world["bilal"], NOISY)
    enroll(client, sessions, storage, world["carol"], CLEAR)
    client.delete("/me/voice", headers=world["carol"].headers)

    assert client.get("/admin/voice-enrollment", headers=world["asha"].headers).status_code == 403
    out = client.get("/admin/voice-enrollment", headers=world["root"].headers).json()
    rows = {p["username"]: p for p in out["people"]}
    assert set(rows) == {"asha", "bilal", "carol", "dev", "root"}  # never Acme's
    assert out["enabled"] is True and out["users"] == 5 and out["enrolled"] == 1
    asha = rows["asha"]
    assert (asha["status"], asha["enrolled"], asha["devices"], asha["quality"]) == (
        "enrolled",
        True,
        2,
        "accepted",
    )
    assert asha["enrolled_at"] and asha["last_updated"] and asha["can_remind"] is False
    assert (rows["bilal"]["status"], rows["bilal"]["quality"]) == (
        "needs_re_recording",
        "too_noisy",
    )
    assert rows["bilal"]["can_remind"] is True
    assert rows["carol"]["status"] == "deleted_by_person" and rows["carol"]["can_remind"] is False
    assert rows["dev"]["status"] == "not_enrolled" and rows["dev"]["devices"] == 0

    acme = client.get("/admin/voice-enrollment", headers=world["acme_admin"].headers).json()
    assert {p["username"] for p in acme["people"]} == {"acme.admin", "mallory"}
    with sessions() as db:
        assert db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "voice_enrollment_overview")
        ).all()


def test_reminders(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    root = world["root"]
    enroll(client, sessions, storage, world["asha"], CLEAR)
    enroll(client, sessions, storage, world["carol"], CLEAR)
    client.delete("/me/voice", headers=world["carol"].headers)

    def remind(who: Actor, by: Actor = root) -> Any:  # noqa: ANN401
        return client.post(f"/admin/voice-enrollment/{who.id}/remind", headers=by.headers)

    assert remind(world["dev"], world["asha"]).status_code == 403  # not an admin
    assert remind(world["mallory"]).status_code == 404  # another organization
    assert remind(world["dev"], world["acme_admin"]).status_code == 404
    assert remind(world["asha"]).status_code == 409  # already enrolled
    carol = remind(world["carol"])
    assert carol.status_code == 409 and "their choice" in carol.json()["detail"]
    assert remind(world["dev"]).status_code == 200
    assert remind(world["dev"]).status_code == 409  # once a day
    assert notes(sessions, world["dev"], enrollment_admin.REMINDER_KIND) == [
        {"reminded_by": "root"}
    ]
    row = next(
        p
        for p in client.get("/admin/voice-enrollment", headers=root.headers).json()["people"]
        if p["username"] == "dev"
    )
    assert row["last_reminded_at"] and row["can_remind"] is False
    with sessions() as db:
        assert db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "voice_enroll_reminder")
        ).one()


def test_the_dashboard_counts_enrolled_users_per_organization(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    enroll(client, sessions, storage, world["asha"], CLEAR)
    enroll(client, sessions, storage, world["dev"], CLEAR)
    enroll(client, sessions, storage, world["mallory"], CLEAR)

    def enrolled(admin: Actor) -> int:
        r = client.get("/admin/performance", headers=admin.headers)
        assert r.status_code == 200, r.text
        return r.json()["speaker_suggestions"]["enrolled_users"]

    assert enrolled(world["root"]) == 2
    assert enrolled(world["acme_admin"]) == 1


# --- never any audio or voiceprint ---------------------------------------------------


def test_no_endpoint_returns_audio_or_a_voiceprint(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    asha, root = world["asha"], world["root"]
    enroll(client, sessions, storage, asha, CLEAR)
    enroll(client, sessions, storage, asha, CLEAR, kind="add")
    enroll(client, sessions, storage, world["bilal"], NOISY)
    remindable = client.post(
        f"/admin/voice-enrollment/{world['dev'].id}/remind", headers=root.headers
    )
    assert remindable.status_code == 200
    with sessions() as db:
        profile = db.get(VoiceProfile, asha.id)
        assert profile is not None
        secret = profile.embedding_encrypted
    markers = [
        base64.b64encode(secret).decode()[:24],
        secret.hex()[:24],
        "0.12345",
        "0.98765",
        base64.b64encode(CLEAR[1000:1060]).decode()[:24],
    ]
    # Every GET route, as the enrolled person and as an admin, with the person's id
    # wherever a path takes an id.
    spec = client.get("/openapi.json").json()
    paths = [path for path, ops in spec["paths"].items() if "get" in ops]
    assert "/admin/voice-enrollment" in paths and "/me/voice" in paths
    checked = 0
    for path in paths:
        url = path
        for name in [p.split("}")[0] for p in path.split("{")[1:]]:
            url = url.replace("{" + name + "}", str(asha.id))
        for who in (asha, root):
            r = client.get(url, headers=who.headers)
            content_type = r.headers.get("content-type", "")
            assert not content_type.startswith("audio/"), url
            if r.status_code == 200:
                checked += 1
            body = r.content.decode("utf-8", errors="replace")
            for marker in markers:
                assert marker not in body, (url, who.username)
    assert checked > 20
    # Nor any response schema with a field that could hold one.
    schemas = spec["components"]["schemas"]
    schema = str(schemas).lower()
    for word in ("embedding_encrypted", "voiceprint_vector", "audio_base64"):
        assert word not in schema
    # The only `embedding` field is what the Indic worker SENDS (10.17: used for voice
    # matching in memory, never stored); no response model has one.
    with_embedding = {n for n, s in schemas.items() if "embedding" in s.get("properties", {})}
    assert with_embedding == {"SpeakerIn"}
    responses = str([op.get("responses") for ops in spec["paths"].values() for op in ops.values()])
    assert "SpeakerIn" not in responses and "ResultTrackIn" not in responses
    # Nor any notification.
    with sessions() as db:
        payloads = str([n.payload for n in db.scalars(select(Notification))])
    assert all(m not in payloads for m in markers)
    assert "embedding" not in payloads and "audio" not in payloads
    # Recordings are gone from Storage.
    assert list(storage._root.rglob("*.bin")) == []
