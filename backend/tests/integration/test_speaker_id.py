"""Speaker identification (plans 10.11-10.15): attendees, opt-in encrypted
voiceprints, matching only enrolled attendees, the speaker editor on a corrected
version, action points following speaker changes, learning only for enrolled people,
invitations, and the suggestion eval. Synthetic audio and meetings only."""

import base64
import io
import uuid
import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.conversations.levels import SegmentLevel
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    SpeakerName,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import Job
from smriti_backend.notifications.models import Notification
from smriti_backend.ops.voice_check import answer_key_report
from smriti_backend.orgs import config
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.settings import Settings, get_settings
from smriti_backend.speaker_id import crypto, voice_api
from smriti_backend.speaker_id.answer_key import Truth, meeting_key
from smriti_backend.speaker_id.editor import latest_results
from smriti_backend.speaker_id.evaluation import suggestion_quality
from smriti_backend.speaker_id.models import (
    EnrollInvite,
    EnrollmentStatus,
    MeetingAttendee,
    SegmentSpeakerOverride,
    SpeakerEdit,
    SpeakerMatchResult,
    SpeakerNegativeExample,
    SpeakerSuggestion,
    SuggestionOutcome,
    SuggestionStatus,
    VoiceEnrollment,
    VoiceProfile,
    VoiceProfileUpdate,
    VoiceProfileVersion,
)
from smriti_backend.storage import LocalFileStorage
from smriti_backend.telemetry import TelemetryWriter, get_telemetry
from smriti_backend.telemetry.models import TelemetryEvent
from smriti_worker import speakers as worker_speakers

from .conftest import Actor, MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration

RATE = 16_000
KEY = base64.b64encode(bytes(range(32))).decode()
# The synthetic voices: a speaker is a sine tone; the fake model maps tone -> vector.
VOICES = {200: [1.0, 0.0, 0.0], 400: [0.0, 1.0, 0.0], 700: [0.0, 0.0, 1.0]}


def all_speech(pcm: np.ndarray) -> list[tuple[int, int]]:
    """Voice activity detection for synthetic tones: all of it is "speech" (the real
    detector, Silero, rightly hears no speech in a sine wave)."""
    return [(0, len(pcm))] if len(pcm) else []


VOICE_MODEL = Settings().voice_model_name


class ToneExtractor:
    """A stand-in for the WeSpeaker model: the dominant tone decides the voice."""

    model_name = VOICE_MODEL

    def embed(self, pcm: np.ndarray) -> list[float] | None:
        if not len(pcm):
            return None
        spectrum = np.abs(np.fft.rfft(pcm.astype("float32")))
        freq = float(np.argmax(spectrum)) * RATE / len(pcm)
        tone = min(VOICES, key=lambda f: abs(f - freq))
        return VOICES[tone]


def wav(tones: list[tuple[int, float]]) -> bytes:
    """Consecutive (frequency, seconds) tones as a 16 kHz mono WAV."""
    parts = []
    for freq, seconds in tones:
        t = np.arange(int(seconds * RATE)) / RATE
        parts.append((8000 * np.sin(2 * np.pi * freq * t)).astype(np.int16))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.concatenate(parts).tobytes())
    return out.getvalue()


@pytest.fixture(autouse=True)
def voiceprint_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICEPRINT_KEY", KEY)
    monkeypatch.setenv("SPEAKER_MATCH_THRESHOLD", "0.5")
    # The synthetic lines are 9 s long: clean speech needed for a suggestion (10.36).
    monkeypatch.setenv("SPEAKER_MATCH_MIN_SPEECH", "5")
    monkeypatch.setenv("VOICE_ENROLL_MIN_SPEECH_SECONDS", "5")
    monkeypatch.setenv("ENROLL_INVITE_AFTER_MEETINGS", "3")
    get_settings.cache_clear()


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> LocalFileStorage:
    store = LocalFileStorage(tmp_path / "storage")
    monkeypatch.setattr(voice_api, "get_storage", lambda: store)
    return store


@pytest.fixture
def writer(client: TestClient, sessions: sessionmaker[Session]) -> TelemetryWriter:
    writer = TelemetryWriter(sessions, flush_seconds=3600)
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    return writer


LINES = [
    ("Speaker 1", "Asha will send the deck"),
    ("Speaker 2", "I will check the numbers"),
    ("Speaker 1", "Let us meet on Friday"),
    ("Speaker 3", "Sounds good"),
]
# Speaker 1 sounds like Asha (200 Hz), Speaker 2 like Ravi (400 Hz), Speaker 3 like 700 Hz.
TONES = [(200, 10.0), (400, 10.0), (200, 10.0), (700, 10.0)]


def enroll_directly(sessions: sessionmaker[Session], actor: Actor, vector: list[float]) -> None:
    with sessions.begin() as db:
        db.add(
            VoiceProfile(
                user_id=actor.id,
                embedding_encrypted=crypto.encrypt_vector(vector, actor.id, get_settings()),
                model=VOICE_MODEL,
                dimension=len(vector),
                samples=1,
                enrolled_seconds=30.0,
                consent_version="test",
                consent_at=datetime.now(UTC),
            )
        )


@pytest.fixture
def world(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    writer: TelemetryWriter,
) -> dict[str, Any]:
    owner, editor, viewer = make_actor("owner"), make_actor("editor"), make_actor("viewer")
    asha, ravi, guest = make_actor("asha"), make_actor("ravi"), make_actor("outsider")
    cid = meeting(sessions, owner, "Planning", 20, LINES)
    key = f"conversations/{cid}/audio/mic.wav"
    storage.save(key, wav(TONES))
    with sessions.begin() as db:
        db.add(
            AudioTrack(
                conversation_id=cid,
                source=TrackSource.MIC,
                storage_key=key,
                content_type="audio/wav",
                size_bytes=1,
                sha256="0" * 64,
            )
        )
        db.add(ConversationAccess(conversation_id=cid, user_id=editor.id, level=AccessLevel.EDITOR))
        db.add(ConversationAccess(conversation_id=cid, user_id=viewer.id, level=AccessLevel.VIEWER))
        for person in (owner, asha):  # Ravi is NOT listed as an attendee
            db.add(
                MeetingAttendee(
                    conversation_id=cid, user_id=person.id, display_name=person.username
                )
            )
        db.add(MeetingAttendee(conversation_id=cid, user_id=None, display_name="Visitor"))
        segs = list(
            db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.conversation_id == cid)
                .order_by(TranscriptSegment.start_ms)
            )
        )
        point = ActionPoint(
            title="Send the deck",
            origin_conversation_id=cid,
            evidence_segment_ids=[str(segs[0].id)],
        )
        db.add(point)
        db.flush()
        db.add(
            ActionPointAssignee(
                action_point_id=point.id,
                display_name="unconfirmed (Speaker 1)",
                speaker_label="Speaker 1",
                confirmed=False,
                evidence_segment_ids=[str(segs[0].id)],
            )
        )
        point_id, seg_ids = point.id, [s.id for s in segs]
    enroll_directly(sessions, asha, VOICES[200])
    enroll_directly(sessions, ravi, VOICES[400])  # enrolled, but not at this meeting
    return {
        "owner": owner,
        "editor": editor,
        "viewer": viewer,
        "asha": asha,
        "ravi": ravi,
        "outsider": guest,
        "cid": cid,
        "point": point_id,
        "segs": seg_ids,
    }


def identify(sessions: sessionmaker[Session], storage: LocalFileStorage, cid: uuid.UUID) -> int:
    return worker_speakers.identify_speakers(
        cid, sessions, storage, get_settings(), ToneExtractor()
    )  # type: ignore[arg-type]


def editor(client: TestClient, actor: Actor, cid: uuid.UUID) -> dict[str, Any]:
    response = client.get(f"/conversations/{cid}/speaker-editor", headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


def speaker(view: dict[str, Any], label: str) -> dict[str, Any]:
    return next(s for s in view["speakers"] if s["label"] == label)


# --- crypto ----------------------------------------------------------------------------


def test_voiceprints_are_encrypted_and_bound_to_their_owner() -> None:
    s = get_settings()
    alice, bob = uuid.uuid4(), uuid.uuid4()
    blob = crypto.encrypt_vector([0.25, -0.5, 1.0], alice, s)
    assert b"\x00\x00\x80>" not in blob  # the float 0.25 is not readable in the blob
    assert crypto.decrypt_vector(blob, alice, s) == [0.25, -0.5, 1.0]
    with pytest.raises(Exception):  # noqa: B017 - InvalidTag: moved to another person
        crypto.decrypt_vector(blob, bob, s)
    assert crypto.encrypt_vector([1.0], alice, s) != crypto.encrypt_vector([1.0], alice, s)
    with pytest.raises(crypto.VoiceprintsDisabled):
        crypto.encrypt(b"x", alice, s.model_copy(update={"voiceprint_key": None}))


# --- attendees (10.11) -------------------------------------------------------------------


def test_attendees_are_typed_at_creation_and_editable_by_editors(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    owner, asha = world["owner"], world["asha"]
    created = client.post(
        "/conversations",
        json={
            "title": "Standup",
            "meeting_type": "in_room",
            "attendees": [{"user_id": str(asha.id)}, {"display_name": "Guest from bank"}],
        },
        headers=owner.headers,
    ).json()
    listed = client.get(f"/conversations/{created['id']}/attendees", headers=owner.headers).json()
    assert sorted((a["display_name"], a["enrolled"]) for a in listed) == [
        ("Guest from bank", False),
        ("asha", True),
        ("owner", False),  # the owner is always an attendee
    ]
    cid = world["cid"]
    url = f"/conversations/{cid}/attendees"
    assert client.post(
        url, json=[{"user_id": str(world["ravi"].id)}], headers=world["viewer"].headers
    ).status_code in (403, 404)
    added = client.post(
        url, json=[{"user_id": str(world["ravi"].id)}], headers=world["editor"].headers
    )
    assert added.status_code == 201 and len(added.json()) == 4
    ravi_row = next(a for a in added.json() if a["display_name"] == "ravi")
    removed = client.delete(f"{url}/{ravi_row['id']}", headers=world["editor"].headers)
    assert removed.status_code == 200 and len(removed.json()) == 3
    with sessions() as db:
        assert db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "meeting_attendees")
        ).all()
        # A diarized meeting is matched again when its attendees change.
        assert db.scalars(select(Job).where(Job.stage == "identify_speakers")).all()


# --- voice enrollment (10.12) --------------------------------------------------------------


def test_enrollment_needs_consent_stores_only_encrypted_audio_and_can_be_deleted(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    asha = world["outsider"]
    consent = client.get("/me/voice/consent", headers=asha.headers).json()
    assert (
        consent["enabled"]
        and "[decide" in consent["text"]
        and "your name, your team" in consent["prompt"]
        and "phone numbers" in consent["prompt"]
        and consent["min_speech_seconds"] == 5
        and consent["max_recordings"] == 2
    )
    audio = wav([(700, 8.0)])
    url = "/me/voice/enrollment"
    files = {"file": ("voice.wav", audio, "audio/wav")}
    no = client.post(
        url,
        files=files,
        data={"consent_version": consent["version"], "agree": "false"},
        headers=asha.headers,
    )
    old = client.post(
        url, files=files, data={"consent_version": "old", "agree": "true"}, headers=asha.headers
    )
    assert no.status_code == 422 and old.status_code == 422
    ok = client.post(
        url,
        files=files,
        data={"consent_version": consent["version"], "agree": "true"},
        headers=asha.headers,
    )
    assert ok.status_code == 202, ok.text
    with sessions() as db:
        row = db.scalars(select(VoiceEnrollment).where(VoiceEnrollment.user_id == asha.id)).one()
        stored = storage.open(row.storage_key).read()  # type: ignore[arg-type]
        assert stored != audio and audio[44:200] not in stored  # encrypted at rest
        assert db.scalars(select(Job).where(Job.stage == "enroll_voice")).one()
        enrollment_id, key = row.id, row.storage_key
    status = worker_speakers.enroll_voice(
        enrollment_id, sessions, storage, get_settings(), ToneExtractor(), detect=all_speech
    )  # type: ignore[arg-type]
    assert status == EnrollmentStatus.DONE
    assert not storage.exists(key)  # the recording is deleted once processed
    mine = client.get("/me/voice", headers=asha.headers).json()
    assert mine["enrolled"] and mine["last_enrollment"]["status"] == "done"
    assert "embedding" not in str(mine).lower()  # never the voiceprint
    with sessions() as db:
        profile = db.get(VoiceProfile, asha.id)
        assert profile is not None
        assert (
            crypto.decrypt_vector(profile.embedding_encrypted, asha.id, get_settings())
            == VOICES[700]
        )
    deleted = client.delete("/me/voice", headers=asha.headers).json()
    assert deleted["enrolled"] is False
    with sessions() as db:
        assert db.get(VoiceProfile, asha.id) is None
        actions = [
            a.action.value
            for a in db.scalars(
                select(AuditLog)
                .where(AuditLog.resource_type == "voice_profile")
                .order_by(AuditLog.id)
            )
        ]
        assert "delete" in actions and "create" in actions


def test_a_too_short_recording_fails_with_a_reason_and_is_deleted(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    person = world["outsider"]
    version = client.get("/me/voice/consent", headers=person.headers).json()["version"]
    client.post(
        "/me/voice/enrollment",
        files={"file": ("v.wav", wav([(200, 2.0)]), "audio/wav")},
        data={"consent_version": version, "agree": "true"},
        headers=person.headers,
    )
    with sessions() as db:
        row = db.scalars(select(VoiceEnrollment).where(VoiceEnrollment.user_id == person.id)).one()
        key, eid = row.storage_key, row.id
    assert (
        worker_speakers.enroll_voice(
            eid, sessions, storage, get_settings(), ToneExtractor(), detect=all_speech
        )
        == EnrollmentStatus.FAILED
    )  # type: ignore[arg-type]
    assert not storage.exists(key)
    last = client.get("/me/voice", headers=person.headers).json()["last_enrollment"]
    assert last["status"] == "failed" and "at least 5 s" in last["error"]


@pytest.mark.parametrize("seconds", [35.0, 78.0, 120.0, 150.0])
def test_a_long_recording_is_measured_whole_and_trimmed_never_split(
    seconds: float,
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    """10.41: one recording of any length is one enrollment; speech is measured across
    all of it; past VOICE_ENROLL_MAX_SECONDS it is trimmed, never split into parts."""
    person = world["outsider"]
    limit = get_settings().voice_enroll_max_seconds
    assert _record(client, person, 200, seconds, "replace") == 202
    assert _process(sessions, storage, person) == "done"
    with sessions() as db:
        rows = db.scalars(select(VoiceEnrollment).where(VoiceEnrollment.user_id == person.id)).all()
        assert len(rows) == 1  # never parts
        metrics = rows[0].quality_metrics or {}
        assert rows[0].quality == "accepted"
        assert metrics["recording_seconds"] == seconds
        assert metrics["used_seconds"] == min(seconds, limit)
        assert metrics["speech_seconds"] == min(seconds, limit)


def _record(client: TestClient, person: Actor, tone: int, seconds: float, kind: str) -> int:
    version = client.get("/me/voice/consent", headers=person.headers).json()["version"]
    return client.post(
        "/me/voice/enrollment",
        files={"file": ("v.wav", wav([(tone, seconds)]), "audio/wav")},
        data={"consent_version": version, "agree": "true", "kind": kind},
        headers=person.headers,
    ).status_code


def _process(sessions: sessionmaker[Session], storage: LocalFileStorage, person: Actor) -> str:
    with sessions() as db:
        row = db.scalars(
            select(VoiceEnrollment)
            .where(VoiceEnrollment.user_id == person.id)
            .order_by(VoiceEnrollment.created_at.desc())
        ).first()
        assert row is not None
        eid = row.id
    return worker_speakers.enroll_voice(
        eid, sessions, storage, get_settings(), ToneExtractor(), detect=all_speech
    ).value  # type: ignore[arg-type]


def test_a_second_recording_on_another_device_is_averaged_in_up_to_the_limit(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    person = world["outsider"]
    assert _record(client, person, 200, 6.0, "add") == 409  # nothing to add to yet
    assert _record(client, person, 200, 6.0, "replace") == 202
    assert _process(sessions, storage, person) == "done"
    # The other device: three times as much speech, a different "voice" (tone).
    assert _record(client, person, 400, 18.0, "add") == 202
    assert _process(sessions, storage, person) == "done"
    mine = client.get("/me/voice", headers=person.headers).json()
    assert mine["recordings"] == 2 and mine["enrolled_seconds"] == 24.0
    assert mine["last_enrollment"]["kind"] == "add"
    with sessions() as db:
        profile = db.get(VoiceProfile, person.id)
        assert profile is not None
        vector = crypto.decrypt_vector(profile.embedding_encrypted, person.id, get_settings())
    # Weighted by speech seconds (6 and 18), then normalised.
    assert vector[1] == pytest.approx(3 * vector[0], rel=1e-3) and vector[2] == 0
    with sessions() as db:
        assert [
            (v.version, v.change)
            for v in db.scalars(select(VoiceProfileVersion).order_by(VoiceProfileVersion.version))
        ] == [(1, "enrolled"), (2, "device_added")]
    assert _record(client, person, 400, 6.0, "add") == 409  # the limit is 2
    # Recording again replaces the voiceprint (one recording again).
    assert _record(client, person, 700, 6.0, "replace") == 202
    assert _process(sessions, storage, person) == "done"
    assert client.get("/me/voice", headers=person.headers).json()["recordings"] == 1
    # 10.38: every change was a version; the re-recording started afresh.
    with sessions() as db:
        versions = [
            (v.version, v.change)
            for v in db.scalars(
                select(VoiceProfileVersion)
                .where(VoiceProfileVersion.user_id == person.id)
                .order_by(VoiceProfileVersion.version)
            )
        ]
        assert versions == [(3, "re_recorded")]
        profile = db.get(VoiceProfile, person.id)
        assert profile is not None and profile.version == 3
        assert profile.anchor_encrypted == profile.embedding_encrypted


def test_enrollment_is_off_without_a_key(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VOICEPRINT_KEY", "")
    get_settings.cache_clear()
    person = world["outsider"]
    assert client.get("/me/voice", headers=person.headers).json()["enabled"] is False
    response = client.post(
        "/me/voice/enrollment",
        files={"file": ("v.wav", b"x", "audio/wav")},
        data={"consent_version": "x", "agree": "true"},
        headers=person.headers,
    )
    assert response.status_code == 503


# --- matching (10.13) ----------------------------------------------------------------------


def test_only_enrolled_attendees_are_suggested_and_only_above_the_threshold(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    assert identify(sessions, storage, world["cid"]) == 1
    view = editor(client, world["owner"], world["cid"])
    one = speaker(view, "Speaker 1")
    assert one["state"] == "unconfirmed" and one["suggestion"]["name"] == "asha"
    assert one["suggestion"]["score"] == pytest.approx(1.0)
    # Speaker 2 sounds exactly like Ravi, but Ravi is not an attendee: unknown.
    assert speaker(view, "Speaker 2")["suggestion"] is None
    assert speaker(view, "Speaker 3")["suggestion"] is None
    assert "embedding" not in str(view).lower()
    with sessions() as db:
        assert db.scalars(select(ActionPointAssignee)).one().confirmed is False  # never assigns


def test_two_speakers_matching_one_person_get_a_merge_hint(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    # Speaker 3's audio is Asha's voice too: diarization split her in two.
    storage.save(
        f"conversations/{world['cid']}/audio/mic.wav",
        wav([(200, 10.0), (400, 10.0), (200, 10.0), (200, 10.0)]),
        overwrite=True,
    )
    identify(sessions, storage, world["cid"])
    view = editor(client, world["owner"], world["cid"])
    assert speaker(view, "Speaker 1")["merge_with"] == ["Speaker 3"]
    assert speaker(view, "Speaker 3")["merge_with"] == ["Speaker 1"]


# --- the speaker editor (10.14) ----------------------------------------------------------------


def test_accepting_a_suggestion_names_the_speaker_assigns_and_learns(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    writer: TelemetryWriter,
) -> None:
    cid, asha = world["cid"], world["asha"]
    identify(sessions, storage, cid)
    url = f"/conversations/{cid}/speakers/Speaker 1/suggestion"
    assert client.post(
        url, json={"decision": "accept"}, headers=world["viewer"].headers
    ).status_code in (403, 404)
    view = client.post(url, json={"decision": "accept"}, headers=world["editor"].headers)
    assert view.status_code == 200, view.text
    assert speaker(view.json(), "Speaker 1")["state"] == "confirmed"
    with sessions() as db:
        named = db.get(SpeakerName, (cid, "Speaker 1"))
        assert named is not None and named.user_id == asha.id
        suggestion = db.scalars(select(SpeakerSuggestion)).one()
        assert (suggestion.status, suggestion.outcome) == (
            SuggestionStatus.ACCEPTED,
            SuggestionOutcome.CORRECT,
        )
        # A corrected version records the edit; the diarized lines are untouched.
        versions = {
            t.kind for t in db.scalars(select(Transcript).where(Transcript.conversation_id == cid))
        }
        assert TranscriptKind.CORRECTED in versions
        assert db.scalars(select(SpeakerEdit)).one().kind.value == "accept"
        # The action point resting on Speaker 1 is now Asha's, and she is told.
        a = db.scalars(select(ActionPointAssignee)).one()
        assert (a.confirmed, a.user_id, a.display_name) == (True, asha.id, "asha")
        assert db.scalars(
            select(Notification).where(
                Notification.user_id == asha.id, Notification.kind == "assignment_changed"
            )
        ).one()
        learn = db.scalars(select(Job).where(Job.stage == "learn_voice")).one()
        assert learn.payload["user_id"] == str(asha.id)
    # Learning: Asha is enrolled, so this meeting refines her voiceprint (once).
    assert worker_speakers.learn_voice(
        cid, "Speaker 1", asha.id, sessions, storage, get_settings(), ToneExtractor()
    )  # type: ignore[arg-type]
    assert not worker_speakers.learn_voice(
        cid, "Speaker 1", asha.id, sessions, storage, get_settings(), ToneExtractor()
    )  # type: ignore[arg-type]
    with sessions() as db:
        profile = db.get(VoiceProfile, asha.id)
        assert profile is not None and profile.samples == 2
        assert db.scalars(select(VoiceProfileUpdate)).one().conversation_id == cid
    writer.flush()
    with sessions() as db:
        kinds = [e.event_type.value for e in db.scalars(select(TelemetryEvent))]
        assert "speaker_suggestion_decided" in kinds and "speaker_edited" in kinds


def test_rejecting_counts_as_wrong_and_assigns_nobody(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid = world["cid"]
    identify(sessions, storage, cid)
    client.post(
        f"/conversations/{cid}/speakers/Speaker 1/suggestion",
        json={"decision": "reject"},
        headers=world["owner"].headers,
    )
    with sessions() as db:
        s = db.scalars(select(SpeakerSuggestion)).one()
        assert (s.status, s.outcome) == (SuggestionStatus.REJECTED, SuggestionOutcome.WRONG)
        assert db.get(SpeakerName, (cid, "Speaker 1")) is None
        assert db.scalars(select(ActionPointAssignee)).one().confirmed is False
    # A new matching run does not suggest the rejected person again.
    assert identify(sessions, storage, cid) == 0


def test_never_a_voiceprint_for_someone_who_did_not_enroll_but_an_invite(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
) -> None:
    owner, nina = world["owner"], make_actor("nina")
    meetings = [world["cid"]] + [
        meeting(sessions, owner, f"Sync {i}", 21 + i, LINES) for i in range(2)
    ]
    for cid in meetings:
        r = client.post(
            f"/conversations/{cid}/speakers/Speaker 2/name",
            json={"user_id": str(nina.id)},
            headers=owner.headers,
        )
        assert r.status_code == 200, r.text
    with sessions() as db:
        assert db.get(VoiceProfile, nina.id) is None
        assert not db.scalars(select(Job).where(Job.stage == "learn_voice")).all()
        assert db.get(EnrollInvite, nina.id) is not None
        invites = db.scalars(
            select(Notification).where(
                Notification.user_id == nina.id, Notification.kind == "invite_to_enroll"
            )
        ).all()
        assert len(invites) == 1  # once
    assert not worker_speakers.learn_voice(
        world["cid"], "Speaker 2", nina.id, sessions, None, get_settings(), ToneExtractor()
    )  # type: ignore[arg-type]


def test_merge_and_move_correct_lines_without_touching_the_diarized_rows(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid, owner, segs = world["cid"], world["owner"], world["segs"]
    merged = client.post(
        f"/conversations/{cid}/speakers/Speaker 3/merge",
        json={"into": "Speaker 2"},
        headers=owner.headers,
    )
    assert merged.status_code == 200, merged.text
    assert [s["label"] for s in merged.json()["speakers"]] == ["Speaker 1", "Speaker 2"]
    lines = client.get(f"/conversations/{cid}/segments", headers=owner.headers).json()
    assert [(x["speaker_label"], x["speaker_moved"]) for x in lines] == [
        ("Speaker 1", False),
        ("Speaker 2", False),
        ("Speaker 1", False),
        ("Speaker 2", True),
    ]
    moved = client.post(
        f"/conversations/{cid}/segments/{segs[2]}/speaker", json={"to": None}, headers=owner.headers
    )
    assert moved.status_code == 200 and "Speaker 4" in [
        s["label"] for s in moved.json()["speakers"]
    ]
    # The action point's line moved? No: it rests on line 0, still Speaker 1.
    with sessions() as db:
        rows = db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.conversation_id == cid)
            .order_by(TranscriptSegment.start_ms)
        ).all()
        assert [r.speaker_label for r in rows] == [
            "Speaker 1",
            "Speaker 2",
            "Speaker 1",
            "Speaker 3",
        ]
        assert len(db.scalars(select(SegmentSpeakerOverride)).all()) == 2
        assert {e.kind.value for e in db.scalars(select(SpeakerEdit))} == {"merge", "move"}
    # Sources (the "why" panel) show the corrected speaker too.
    source = client.get(
        "/sources", params={"segment_ids": [str(segs[3])]}, headers=owner.headers
    ).json()
    assert source[0]["speaker"] == "Speaker 2"
    bad = client.post(
        f"/conversations/{cid}/speakers/Speaker 1/merge",
        json={"into": "Speaker 1"},
        headers=owner.headers,
    )
    assert bad.status_code == 409


def test_moving_a_cited_line_and_unknown_take_back_an_assignment_with_notice(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid, owner, asha, segs = world["cid"], world["owner"], world["asha"], world["segs"]
    client.post(
        f"/conversations/{cid}/speakers/Speaker 1/name",
        json={"user_id": str(asha.id)},
        headers=owner.headers,
    )
    client.post(
        f"/conversations/{cid}/speakers/Speaker 2/name",
        json={"display_name": "ravi"},
        headers=owner.headers,
    )
    # The cited line was really said by Speaker 2 (Ravi): the action point follows it.
    client.post(
        f"/conversations/{cid}/segments/{segs[0]}/speaker",
        json={"to": "Speaker 2"},
        headers=owner.headers,
    )
    with sessions() as db:
        a = db.scalars(select(ActionPointAssignee)).one()
        assert (a.speaker_label, a.display_name, a.user_id) == (
            "Speaker 2",
            "ravi",
            world["ravi"].id,
        )
        told = {
            n.user_id
            for n in db.scalars(
                select(Notification).where(Notification.kind == "assignment_changed")
            )
        }
        assert {asha.id, world["ravi"].id} <= told
    client.post(f"/conversations/{cid}/speakers/Speaker 2/unknown", headers=owner.headers)
    view = editor(client, owner, cid)
    assert speaker(view, "Speaker 2")["state"] == "unknown"
    with sessions() as db:
        a = db.scalars(select(ActionPointAssignee)).one()
        assert (a.confirmed, a.user_id, a.display_name) == (False, None, "unconfirmed (Speaker 2)")


def test_the_mic_of_an_online_meeting_is_the_recording_user(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid, owner = world["cid"], world["owner"]
    with sessions.begin() as db:
        conversation = db.get(Conversation, cid)
        assert conversation is not None
        conversation.meeting_type = MeetingType.ONLINE
        for s in db.scalars(
            select(TranscriptSegment).where(
                TranscriptSegment.conversation_id == cid,
                TranscriptSegment.speaker_label == "Speaker 1",
            )
        ):
            s.speaker_label = "Me"
    r = client.post(
        f"/conversations/{cid}/speakers/Me/name",
        json={"display_name": "someone"},
        headers=owner.headers,
    )
    assert r.status_code == 409
    assert speaker(editor(client, owner, cid), "Me")["state"] == "me"


# --- the eval (10.15) ------------------------------------------------------------------------


def test_suggestion_quality_comes_from_confirmations(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid, owner = world["cid"], world["owner"]
    storage.save(
        f"conversations/{cid}/audio/mic.wav",
        wav([(200, 10.0), (400, 10.0), (200, 10.0), (200, 10.0)]),
        overwrite=True,
    )
    assert identify(sessions, storage, cid) == 2  # Speaker 1 and 3 both sound like Asha
    client.post(
        f"/conversations/{cid}/speakers/Speaker 1/suggestion",
        json={"decision": "accept"},
        headers=owner.headers,
    )
    client.post(
        f"/conversations/{cid}/speakers/Speaker 3/suggestion",
        json={"decision": "reject"},
        headers=owner.headers,
    )
    from zoneinfo import ZoneInfo

    now = datetime.now(UTC)
    with sessions() as db:
        org = config.operator(db).id
        q = suggestion_quality(
            db, now - timedelta(days=1), now + timedelta(days=1), ZoneInfo("Asia/Kolkata"), org
        )
    assert (q["suggested"], q["judged"], q["correct"], q["wrong"]) == (2, 2, 1, 1)
    assert (q["accuracy"], q["false_suggestion_rate"]) == (0.5, 0.5)


def test_the_dashboard_shows_suggestion_quality(
    client: TestClient, world: dict[str, Any], make_actor: MakeActor
) -> None:
    admin = make_actor("root", Role.ADMIN)
    body = client.get("/admin/performance", headers=admin.headers).json()
    assert {"accuracy", "false_suggestion_rate", "missed", "days"} <= set(
        body["speaker_suggestions"]
    )


# --- speaker count, Re-identify, Split (plan 10.20) -------------------------------------


def test_the_number_of_speakers_is_set_by_editors_and_audited(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid = world["cid"]
    url = f"/conversations/{cid}/expected-speakers"
    assert editor(client, world["owner"], cid)["speakers_hint"] == 3  # the three attendees
    assert client.put(
        url, json={"expected_speakers": 4}, headers=world["viewer"].headers
    ).status_code in (403, 404)
    assert (
        client.put(url, json={"expected_speakers": 0}, headers=world["editor"].headers).status_code
        == 422
    )
    view = client.put(url, json={"expected_speakers": 4}, headers=world["editor"].headers).json()
    assert (view["expected_speakers"], view["speakers_hint"]) == (4, 4)
    with sessions() as db:
        entry = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "expected_speakers")
        ).one()
        assert entry.details == {"from": None, "to": 4}


def test_reidentify_queues_a_diarization_with_the_target_once_for_editors(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid = world["cid"]
    url = f"/conversations/{cid}/speakers/reidentify"
    no_raw = client.post(url, json={"num_speakers": 3}, headers=world["owner"].headers)
    assert no_raw.status_code == 409  # nothing to label again without a transcript
    with sessions.begin() as db:
        db.add(
            Transcript(conversation_id=cid, kind=TranscriptKind.RAW_ASR, provider="indic_worker")
        )
    assert client.post(
        url, json={"num_speakers": 3}, headers=world["viewer"].headers
    ).status_code in (403, 404)
    r = client.post(url, json={"num_speakers": 3}, headers=world["editor"].headers)
    assert r.status_code == 200, r.text
    with sessions() as db:
        job = db.get(Job, uuid.UUID(r.json()["job_id"]))
        assert job is not None and job.stage == "diarize"
        assert job.payload["reidentify"]["num_speakers"] == 3
        assert job.payload["reidentify"]["actor_id"] == str(world["editor"].id)
    # Already labelling speakers: not twice at once.
    assert (
        client.post(url, json={"num_speakers": 2}, headers=world["owner"].headers).status_code
        == 409
    )


def test_split_makes_the_ticked_lines_a_new_speaker(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    cid = world["cid"]
    view = editor(client, world["owner"], cid)
    one = speaker(view, "Speaker 1")
    assert one["lines"] == 2
    with sessions() as db:
        lines = [
            s.id
            for s in db.scalars(
                select(TranscriptSegment)
                .where(
                    TranscriptSegment.conversation_id == cid,
                    TranscriptSegment.speaker_label == "Speaker 1",
                )
                .order_by(TranscriptSegment.start_ms)
            )
        ]
    url = f"/conversations/{cid}/speakers/Speaker%201/split"
    everything = client.post(
        url, json={"segment_ids": [str(i) for i in lines]}, headers=world["editor"].headers
    )
    assert everything.status_code == 409  # at least one line stays
    other = client.post(
        url, json={"segment_ids": [str(uuid.uuid4())]}, headers=world["editor"].headers
    )
    assert other.status_code == 409
    done = client.post(url, json={"segment_ids": [str(lines[1])]}, headers=world["editor"].headers)
    assert done.status_code == 200, done.text
    after = done.json()
    assert speaker(after, "Speaker 1")["lines"] == 1
    new = [s for s in after["speakers"] if s["label"] not in {x["label"] for x in view["speakers"]}]
    assert len(new) == 1 and new[0]["lines"] == 1
    with sessions() as db:
        edit = db.scalars(select(SpeakerEdit).order_by(SpeakerEdit.created_at.desc())).first()
        assert (
            edit is not None
            and edit.details["split"] == 1
            and edit.details["to"] == new[0]["label"]
        )


# --- corrections teach Smriti (plan 10.26) ---------------------------------------------


def test_naming_a_speaker_in_the_editor_settles_the_suggestion_and_teaches_the_voice(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    make_actor: MakeActor,
) -> None:
    """A correction made by naming a speaker directly (not via Accept / Reject) counts:
    the suggestion it overrides is wrong (a negative example for the pair, 10.38), the
    person named would learn from it if enrolled, and the dashboard's suggestion
    accuracy moves. Here the voice is far from Ravi's voiceprint, so it is not learned
    from (10.38: probably a wrong name)."""
    cid, owner, ravi = world["cid"], world["owner"], world["ravi"]
    assert identify(sessions, storage, cid) == 1  # Speaker 1 sounds like Asha
    admin = make_actor("root", Role.ADMIN)

    named = client.post(
        f"/conversations/{cid}/speakers/Speaker 1/name",
        json={"user_id": str(ravi.id)},
        headers=owner.headers,
    )

    assert named.status_code == 200, named.text
    assert speaker(named.json(), "Speaker 1")["state"] == "confirmed"
    with sessions() as db:
        s = db.scalars(select(SpeakerSuggestion)).one()
        assert (s.status, s.outcome) == (SuggestionStatus.SUPERSEDED, SuggestionOutcome.WRONG)
        learn = db.scalars(select(Job).where(Job.stage == "learn_voice")).one()
        assert learn.payload == {
            "conversation_id": str(cid),
            "speaker_label": "Speaker 1",
            "user_id": str(ravi.id),
            "taught_by": str(owner.id),
        }
        negative = db.scalars(select(SpeakerNegativeExample)).one()
        assert (negative.kind, negative.suggested_user_id, negative.actual_user_id) == (
            "named_other",
            world["asha"].id,
            ravi.id,
        )
    quality = client.get("/admin/performance", headers=admin.headers).json()["speaker_suggestions"]
    assert (quality["judged"], quality["correct"], quality["wrong"]) == (1, 0, 1)
    assert quality["accuracy"] == 0.0
    # Asha's voice is not learned into Ravi's voiceprint; the skip is kept (once).
    assert not worker_speakers.learn_voice(
        cid, "Speaker 1", ravi.id, sessions, storage, get_settings(), ToneExtractor(), owner.id
    )  # type: ignore[arg-type]
    with sessions() as db:
        assert db.get(VoiceProfile, ravi.id).samples == 1  # type: ignore[union-attr]
        update = db.scalars(select(VoiceProfileUpdate)).one()
        assert (update.applied, update.reason, update.taught_by) == (
            False,
            "too_different",
            owner.id,
        )


def test_naming_the_suggested_person_counts_as_correct(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid, owner, asha = world["cid"], world["owner"], world["asha"]
    identify(sessions, storage, cid)

    client.post(
        f"/conversations/{cid}/speakers/Speaker 1/name",
        json={"user_id": str(asha.id)},
        headers=owner.headers,
    )

    with sessions() as db:
        s = db.scalars(select(SpeakerSuggestion)).one()
        assert (s.status, s.outcome) == (SuggestionStatus.ACCEPTED, SuggestionOutcome.CORRECT)


# --- meetings without attendees (10.30) ----------------------------------------------------


def test_without_attendees_everyone_enrolled_in_the_organization_is_compared_more_strictly(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from smriti_backend.auth.service import create_local_user
    from smriti_backend.orgs.models import Organization

    monkeypatch.setenv("SPEAKER_MATCH_THRESHOLD_NO_ATTENDEES", "0.65")
    get_settings.cache_clear()
    cid = world["cid"]
    with sessions.begin() as db:  # only the owner is left: no attendees
        for a in db.scalars(select(MeetingAttendee).where(MeetingAttendee.conversation_id == cid)):
            if a.user_id != world["owner"].id:
                db.delete(a)
        acme = Organization(slug="acme", name="Acme", sign_in_domain="acme.test")
        db.add(acme)
        db.flush()
        stranger = create_local_user(
            db, username="stranger", password="x" * 12, organization_id=acme.id
        )
        stranger_id = stranger.id
    # Speaker 3 (700 Hz) is 0.6 like the outsider (above 0.5, below 0.65) and exactly
    # like someone in another organization, who is never compared.
    enroll_directly(sessions, world["outsider"], [0.8, 0.0, 0.6])
    enroll_directly(sessions, SimpleNamespace(id=stranger_id), VOICES[700])  # type: ignore[arg-type]

    assert identify(sessions, storage, cid) == 2
    view = editor(client, world["owner"], cid)
    assert speaker(view, "Speaker 1")["suggestion"]["name"] == "asha"
    assert speaker(view, "Speaker 2")["suggestion"]["name"] == "ravi"  # not an attendee
    assert speaker(view, "Speaker 3")["suggestion"] is None
    with sessions() as db:
        rows = db.scalars(select(SpeakerSuggestion)).all()
        assert {r.threshold for r in rows} == {0.65}
        assert stranger_id not in {r.user_id for r in rows}
        audit = db.scalars(
            select(AuditLog)
            .where(AuditLog.resource_type == "speaker_suggestions")
            .order_by(AuditLog.occurred_at.desc())
        ).first()
        assert audit is not None
        assert audit.details["scope"] == "organization"
        assert audit.details["enrolled_attendees"] == 3  # asha, ravi, outsider

    # With an attendee again, only enrolled attendees at the usual threshold.
    with sessions.begin() as db:
        db.add(MeetingAttendee(conversation_id=cid, user_id=world["asha"].id, display_name="asha"))
    assert identify(sessions, storage, cid) == 1
    view = editor(client, world["owner"], cid)
    assert speaker(view, "Speaker 2")["suggestion"] is None


# --- suggest only when clear (10.36) -------------------------------------------------------


def results(sessions: sessionmaker[Session], cid: uuid.UUID) -> dict[str, SpeakerMatchResult]:
    with sessions() as db:
        return latest_results(db, cid)


def test_every_speaker_gets_a_result_and_unknown_ones_their_reason(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert identify(sessions, storage, world["cid"]) == 1
    found = results(sessions, world["cid"])
    assert found["Speaker 1"].outcome == "suggested" and found["Speaker 1"].clean_seconds == 18
    # Speaker 2 sounds like Ravi, who is not an attendee: nobody enrolled is close.
    assert (found["Speaker 2"].outcome, found["Speaker 2"].reason) == ("unknown", "not_enrolled")
    view = editor(client, world["owner"], world["cid"])
    two = speaker(view, "Speaker 2")["match"]
    assert two["message"] == "Unknown: does not match anyone enrolled"
    assert two["score"] == pytest.approx(0.0) and two["threshold"] == 0.5
    assert speaker(view, "Speaker 1")["match"]["outcome"] == "suggested"
    assert "embedding" not in str(view).lower()

    # 10 s of clean speech needed: the 9 s speakers are now "not enough speech".
    monkeypatch.setenv("SPEAKER_MATCH_MIN_SPEECH", "10")
    get_settings.cache_clear()
    assert identify(sessions, storage, world["cid"]) == 1
    view = editor(client, world["owner"], world["cid"])
    assert speaker(view, "Speaker 3")["match"]["message"] == (
        "Unknown: not enough clear speech to recognise the voice"
    )
    with sessions() as db:
        audit = db.scalars(
            select(AuditLog)
            .where(AuditLog.resource_type == "speaker_suggestions")
            .order_by(AuditLog.occurred_at.desc())
        ).first()
        assert audit is not None and audit.details["unknown"] == {"not_enough_speech": 2}


def test_a_voice_close_to_two_people_is_could_be_either(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    with sessions.begin() as db:
        db.add(
            MeetingAttendee(
                conversation_id=world["cid"], user_id=world["ravi"].id, display_name="ravi"
            )
        )
        profile = db.get(VoiceProfile, world["ravi"].id)
        assert profile is not None  # Ravi's voice is nearly Asha's: 0.95 against her tone
        profile.embedding_encrypted = crypto.encrypt_vector(
            [0.95, 0.312, 0.0], world["ravi"].id, get_settings()
        )
    assert identify(sessions, storage, world["cid"]) == 0
    one = speaker(editor(client, world["owner"], world["cid"]), "Speaker 1")
    assert one["suggestion"] is None
    assert one["match"]["reason"] == "ambiguous" and one["match"]["could_be"] == ["asha", "ravi"]
    assert one["match"]["message"] == "Unknown: could be asha or ravi"


def test_two_voices_under_one_label_are_mixed_voices(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    with sessions.begin() as db:
        db.add(
            MeetingAttendee(
                conversation_id=world["cid"], user_id=world["ravi"].id, display_name="ravi"
            )
        )
    # Speaker 1's second line is Ravi's voice: diarization put two people under one label.
    storage.save(
        f"conversations/{world['cid']}/audio/mic.wav",
        wav([(200, 10.0), (700, 10.0), (400, 10.0), (700, 10.0)]),
        overwrite=True,
    )
    assert identify(sessions, storage, world["cid"]) == 0
    one = results(sessions, world["cid"])["Speaker 1"]
    assert one.reason == "mixed_voices" and one.consistency == pytest.approx(0.5, abs=0.15)
    view = editor(client, world["owner"], world["cid"])
    assert speaker(view, "Speaker 1")["match"]["message"] == "Unknown: mixed voices, please split"


def test_faint_lines_do_not_count_and_say_too_faint(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    with sessions.begin() as db:
        for seg_id in (world["segs"][0], world["segs"][2]):  # both of Speaker 1's lines
            db.add(SegmentLevel(segment_id=seg_id, conversation_id=world["cid"], level_dbfs=-52))
    assert identify(sessions, storage, world["cid"]) == 0
    one = results(sessions, world["cid"])["Speaker 1"]
    assert (one.reason, one.clean_seconds, one.faint_seconds) == ("too_faint", 0, 18)
    view = editor(client, world["owner"], world["cid"])
    assert (
        speaker(view, "Speaker 1")["match"]["message"]
        == "Unknown: too faint to recognise the voice"
    )


def test_a_new_run_shows_only_its_own_results(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    identify(sessions, storage, world["cid"])
    with sessions.begin() as db:
        db.add(
            SegmentLevel(segment_id=world["segs"][0], conversation_id=world["cid"], level_dbfs=-52)
        )
        db.add(
            SegmentLevel(segment_id=world["segs"][2], conversation_id=world["cid"], level_dbfs=-52)
        )
    identify(sessions, storage, world["cid"])
    one = speaker(editor(client, world["owner"], world["cid"]), "Speaker 1")
    assert one["suggestion"] is None and one["match"]["reason"] == "too_faint"


# --- 10.43 / 10.47: Not enrolled and the answer key ---------------------------------


def _not_enrolled(
    client: TestClient, actor: Actor, cid: uuid.UUID, label: str, name: str | None = None
) -> httpx.Response:
    return client.post(
        f"/conversations/{cid}/speakers/{label}/not-enrolled",
        json={"display_name": name},
        headers=actor.headers,
    )


def test_not_enrolled_settles_the_suggestion_and_is_never_matched_again(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    cid, owner = world["cid"], world["owner"]
    assert identify(sessions, storage, cid) == 1  # Speaker 1 sounds like Asha
    r = _not_enrolled(client, owner, cid, "Speaker 1")
    assert r.status_code == 200, r.text
    s1 = speaker(r.json(), "Speaker 1")
    assert (s1["state"], s1["name"], s1["user_id"]) == ("not_enrolled", None, None)
    with sessions() as db:
        s = db.scalars(select(SpeakerSuggestion)).one()
        assert (s.status, s.outcome) == (SuggestionStatus.REJECTED, SuggestionOutcome.WRONG)
        assert (
            db.scalars(select(SpeakerNegativeExample)).one().suggested_user_id == world["asha"].id
        )
        audit = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "speaker").order_by(AuditLog.id.desc())
        ).first()
        assert audit is not None and audit.details["kind"] == "not_enrolled"
    identify(sessions, storage, cid)
    with sessions() as db:
        newest = db.scalars(
            select(SpeakerMatchResult).order_by(SpeakerMatchResult.created_at.desc())
        ).first()
        assert newest is not None
        run = db.scalars(
            select(SpeakerMatchResult.speaker_label).where(
                SpeakerMatchResult.run_id == newest.run_id
            )
        ).all()
        assert "Speaker 1" not in run


def test_a_name_for_this_meeting_only_is_never_linked_to_a_user_or_a_voice(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
) -> None:
    cid, owner = world["cid"], world["owner"]
    # "ravi" is a Smriti user with a voiceprint: a typed name must not become him.
    r = _not_enrolled(client, owner, cid, "Speaker 2", "ravi")
    assert r.status_code == 200, r.text
    s2 = speaker(r.json(), "Speaker 2")
    assert (s2["state"], s2["name"], s2["user_id"], s2["enrolled"]) == (
        "not_enrolled",
        "ravi",
        None,
        None,
    )
    with sessions() as db:
        named = db.get(SpeakerName, (cid, "Speaker 2"))
        assert named is not None and named.user_id is None
        assert db.get(VoiceProfile, world["outsider"].id) is None
    # Cleared again: no name.
    s2 = speaker(_not_enrolled(client, owner, cid, "Speaker 2").json(), "Speaker 2")
    assert (s2["state"], s2["name"]) == ("not_enrolled", None)
    # Naming them later as a person replaces the mark.
    r = client.post(
        f"/conversations/{cid}/speakers/Speaker 2/name",
        json={"user_id": str(world["asha"].id)},
        headers=owner.headers,
    )
    s2 = speaker(r.json(), "Speaker 2")
    assert (s2["state"], s2["enrolled"]) == ("confirmed", True)


def test_only_editors_mark_and_me_cannot_be_marked(
    client: TestClient, world: dict[str, Any]
) -> None:
    cid = world["cid"]
    assert _not_enrolled(client, world["viewer"], cid, "Speaker 1").status_code in (403, 404)
    assert _not_enrolled(client, world["editor"], cid, "Speaker 1").status_code == 200
    assert _not_enrolled(client, world["owner"], cid, "Speaker 9").status_code == 409


def test_merging_carries_the_mark(client: TestClient, world: dict[str, Any]) -> None:
    cid, owner = world["cid"], world["owner"]
    _not_enrolled(client, owner, cid, "Speaker 3")
    r = client.post(
        f"/conversations/{cid}/speakers/Speaker 3/merge",
        json={"into": "Speaker 2"},
        headers=owner.headers,
    )
    assert r.status_code == 200, r.text
    assert speaker(r.json(), "Speaker 2")["state"] == "not_enrolled"


def test_the_answer_key_and_its_start_up_report(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
) -> None:
    cid, owner = world["cid"], world["owner"]
    with sessions() as db:
        key = meeting_key(db, cid)
        assert key is not None and not key.labelled
        assert {e.truth for e in key.entries} == {Truth.UNLABELLED}
    client.post(
        f"/conversations/{cid}/speakers/Speaker 1/name",
        json={"user_id": str(world["asha"].id)},
        headers=owner.headers,
    )
    # A confirmed user without a voiceprint is a not-enrolled person.
    client.post(
        f"/conversations/{cid}/speakers/Speaker 2/name",
        json={"user_id": str(world["outsider"].id)},
        headers=owner.headers,
    )
    client.post(f"/conversations/{cid}/speakers/Speaker 3/unknown", headers=owner.headers)
    with sessions() as db:
        key = meeting_key(db, cid)
        assert key is not None
        truths = {e.label: (e.truth, e.user_id) for e in key.entries}
        assert truths == {
            "Speaker 1": (Truth.ENROLLED, world["asha"].id),
            "Speaker 2": (Truth.NOT_ENROLLED, None),
            "Speaker 3": (Truth.UNKNOWN, None),
        }
        assert not key.labelled
    _not_enrolled(client, owner, cid, "Speaker 3")
    with sessions() as db:
        key = meeting_key(db, cid)
        assert key is not None and key.labelled and key.people == 3
        from smriti_backend.orgs.models import Organization

        org = db.scalars(select(Organization.id).where(Organization.is_operator.is_(True))).one()
        report = answer_key_report(db, org, "Planning", 0)
    assert report == {
        "meeting": 0,
        "matches": 1,
        "speakers": 3,
        "enrolled": 1,
        "enrolled_people": 1,
        "not_enrolled": 2,
        "unknown": 0,
        "unlabelled": 0,
        "people": 3,
        "labelled": True,
        "speech_seconds": report["speech_seconds"],
        "labelled_speech_share": 1.0,
    }
    assert "Planning" not in str(report)


def test_the_open_set_voice_eval_counts_wrong_names_numbers_only(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """10.43-10.45 end to end on synthetic tones: Speaker 1 is Asha (enrolled);
    Speaker 2 is someone NOT enrolled who sounds exactly like Ravi (enrolled): the
    current rules name Ravi, a wrong name to a not-enrolled speaker; Speaker 3 is not
    enrolled and sounds like nobody."""
    from smriti_backend.metrics.models import EvalRun
    from smriti_worker import voice_eval

    cid, owner = world["cid"], world["owner"]
    client.post(
        f"/conversations/{cid}/speakers/Speaker 1/name",
        json={"user_id": str(world["asha"].id)},
        headers=owner.headers,
    )
    for label in ("Speaker 2", "Speaker 3"):
        client.post(
            f"/conversations/{cid}/speakers/{label}/not-enrolled",
            json={"display_name": None},
            headers=owner.headers,
        )

    from smriti_backend.jobs import Job, PostgresJobQueue
    from smriti_worker import voice_clips, voice_host

    class Fake:
        def __init__(self) -> None:
            self.seconds_in, self.seconds_spent = 1.0, 0.1

        def embed(self, pcm: np.ndarray | None) -> np.ndarray | None:
            v = ToneExtractor().embed(pcm) if pcm is not None else None
            return None if v is None else voice_eval.unit(np.asarray(v, dtype=float))

    real_prints = voice_eval.enrolled_prints
    monkeypatch.setattr(
        voice_eval,
        "enrolled_prints",
        lambda s, st, org, model: real_prints(s, st, org, VOICE_MODEL),
    )
    monkeypatch.setenv("VOICE_EMBED_KEY", base64.b64encode(bytes(range(32, 64))).decode())
    get_settings.cache_clear()
    rng = np.random.default_rng(0)
    cohort = voice_eval.unit(rng.standard_normal((20, 3)))
    queue = PostgresJobQueue(sessions, default_max_attempts=1, retry_backoff_seconds=0)
    caplog.set_level("INFO")
    # 10.60: planned here (no model or audio in the app), embedded by the host (played
    # in-process), scored here.
    planned = voice_eval.plan(
        sessions, storage, get_settings(), models=False, batch=False, queue=queue
    )
    assert planned["status"].startswith("queued"), planned
    score_id = voice_host.run_in_process(
        sessions, storage, get_settings(), queue, lambda name: Fake(), lambda name: cohort
    )
    with sessions() as db:
        embed_id = db.get(Job, uuid.UUID(score_id)).payload["embed_job_id"]
    result = voice_clips.score_job(sessions, storage, get_settings(), embed_id)
    now = result["matching_now"]
    assert (now["speakers"], now["enrolled_speakers"], now["not_enrolled_speakers"]) == (3, 1, 2)
    assert (now["correct"], now["wrong_to_not_enrolled"], now["wrong_to_enrolled"]) == (1, 1, 0)
    assert now["wrong_name_rate"] == 0.5 and now["coverage"] == 1.0
    assert result["answer_key"]["fully_labelled"] == 1
    assert result["stored_diarization"]["people"] == [3]
    assert result["stored_diarization"]["clusters"] == [3]
    assert result["count_live_best"] is not None
    assert "asnorm_top10" in result["open_set"]["variants"]
    logged = " ".join(r.getMessage() for r in caplog.records if "VOICE EVAL" in r.getMessage())
    assert "MATCHING NOW" in logged and "Planning" not in logged
    for name in ("asha", "ravi", "outsider"):
        assert world[name].username not in logged
    with sessions() as db:
        run = db.scalars(select(EvalRun).where(EvalRun.suite == "voice_matching")).one()
        assert run.totals["matching_now.wrong_names"] == 1.0


def test_a_recurring_typed_name_suggests_an_invite_to_the_admins_once(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
) -> None:
    owner = world["owner"]
    admin = make_actor("root", Role.ADMIN)
    meetings = [world["cid"]] + [
        meeting(sessions, owner, f"Sync {i}", 21 + i, LINES) for i in range(2)
    ]
    url = "/conversations/{}/speakers/Speaker 2/invite-suggestion"
    for n, cid in enumerate(meetings, start=1):
        r = client.post(
            f"/conversations/{cid}/speakers/Speaker 2/not-enrolled",
            json={"display_name": " guest  RAO " if n == 2 else "Guest Rao"},
            headers=owner.headers,
        )
        s2 = speaker(r.json(), "Speaker 2")
        assert (s2["named_meetings"], s2["invite_suggested"]) == (n, n >= 3)
        if n < 3:
            assert client.post(url.format(cid), headers=owner.headers).status_code == 409
    r = client.post(url.format(meetings[-1]), headers=owner.headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"meetings": 3, "notified": 1, "already": False}
    again = client.post(url.format(meetings[0]), headers=owner.headers).json()
    assert again["already"] is True and again["notified"] == 0
    with sessions() as db:
        notes = db.scalars(
            select(Notification).where(Notification.kind == "enroll_invite_suggested")
        ).all()
        assert [n.user_id for n in notes] == [admin.id]
        # Only the name's text was counted: no voiceprint for anyone new.
        assert db.scalar(select(func.count()).select_from(VoiceProfile)) == 2
    # Someone who can open only one of the meetings sees a count of one.
    viewer = world["viewer"]
    assert speaker(editor(client, viewer, world["cid"]), "Speaker 2")["named_meetings"] == 1


def test_score_normalization_uses_a_public_cohort_and_keeps_no_voice(
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """10.45: with SPEAKER_MATCH_SCORE_NORM=asnorm, scores are normalized against the
    cached public cohort; the run says so in its audit entry; nothing new is stored."""
    settings = get_settings()
    cohort = tmp_path / "cohort"
    cohort.mkdir()
    rng = np.random.default_rng(3)
    vectors = rng.standard_normal((30, 3))
    np.save(
        cohort / f"librispeech-{VOICE_MODEL.split(':')[1]}.npy",
        vectors / np.linalg.norm(vectors, axis=1)[:, None],
    )
    monkeypatch.setattr(settings, "voice_eval_dir", tmp_path)
    monkeypatch.setattr(settings, "speaker_match_score_norm", "asnorm")
    monkeypatch.setattr(settings, "speaker_match_norm_top_k", 10)
    monkeypatch.setattr(settings, "speaker_match_norm_threshold", 1.0)
    with sessions() as db:
        profiles_before = db.scalar(select(func.count()).select_from(VoiceProfile))
    found = identify(sessions, storage, world["cid"])
    with sessions() as db:
        audit = db.scalars(
            select(AuditLog)
            .where(AuditLog.resource_type == "speaker_suggestions")
            .order_by(AuditLog.id.desc())
        ).first()
        assert audit is not None and audit.details["score_norm"] == "asnorm:30"
        assert audit.details["threshold"] == 1.0
        assert db.scalar(select(func.count()).select_from(VoiceProfile)) == profiles_before
    # Asha's voice is clearly hers on the normalized scale too.
    assert found == 1


# --- Confirm speakers (10.74) -------------------------------------------------------------


def test_the_owner_is_asked_once_per_fresh_meeting(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    from datetime import timedelta

    from smriti_backend.conversations.models import Conversation
    from smriti_backend.notifications.models import Notification

    cid = world["cid"]

    def asked() -> list[Notification]:
        with sessions() as db:
            return list(
                db.scalars(select(Notification).where(Notification.kind == "speakers_to_confirm"))
            )

    def finished(ago: timedelta) -> None:
        with sessions.begin() as db:
            db.get(Conversation, cid).recording_completed_at = datetime.now(UTC) - ago  # type: ignore[union-attr]

    finished(timedelta(days=5))  # matching run again on an old meeting asks nobody
    identify(sessions, storage, cid)
    assert asked() == []
    finished(timedelta(minutes=5))
    identify(sessions, storage, cid)
    identify(sessions, storage, cid)
    [n] = asked()
    assert n.user_id == world["owner"].id
    assert (n.payload["speakers"], n.payload["suggested"]) == (3, 1)


def test_clips_are_times_only_and_for_editors(client: TestClient, world: dict[str, Any]) -> None:
    url = f"/conversations/{world['cid']}/speaker-clips"
    r = client.get(url, headers=world["editor"].headers)
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"Speaker 1", "Speaker 2", "Speaker 3"}
    assert len(r.json()["Speaker 1"]) == 2  # one in each of the two lines
    for clip in r.json()["Speaker 1"]:
        assert set(clip) == {"source", "start_ms", "end_ms"}
        assert 0 < clip["end_ms"] - clip["start_ms"] <= 8000
    assert client.get(url, headers=world["viewer"].headers).status_code == 403
    assert client.get(url, headers=world["outsider"].headers).status_code == 404


def test_two_people_mixed_is_never_named_learned_or_kept(
    client: TestClient,
    world: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    from smriti_worker.keep_decided import load_decided

    cid, headers = world["cid"], world["editor"].headers
    assert identify(sessions, storage, cid) == 1
    r = client.post(f"/conversations/{cid}/speakers/Speaker 1/mixed", headers=headers)
    assert r.status_code == 200, r.text
    one = speaker(r.json(), "Speaker 1")
    assert (one["state"], one["name"], one["suggestion"]) == ("mixed", None, None)
    client.post(
        f"/conversations/{cid}/speakers/Speaker 2/not-enrolled",
        json={"display_name": None},
        headers=headers,
    )
    assert identify(sessions, storage, cid) == 0  # not matched again
    with sessions() as db:
        s = db.scalars(select(SpeakerSuggestion)).one()
        assert (s.status, s.outcome) == (SuggestionStatus.SUPERSEDED, None)
        assert db.scalars(select(SpeakerNegativeExample)).all() == []
        # Separating again may change the mixed speaker, not the decided one.
        assert load_decided(db, cid).labels == {"Speaker 2"}
    viewer = client.post(
        f"/conversations/{cid}/speakers/Speaker 3/mixed", headers=world["viewer"].headers
    )
    assert viewer.status_code == 403
