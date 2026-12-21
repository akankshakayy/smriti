"""Voice commands (plans 18.9-18.13), synthetic audio only.

- The command audio goes only to the organization's on-prem recognizer (its service
  token), in memory: nothing of it, or of the words, is stored or audited (numbers only).
- What the rules understand comes back with timings; a recording only hears
  "Smriti, stop recording".
- Voice off in Settings, the recognizer offline, bad audio, a recognizer that never
  answers: plain refusals, audited.
- The dialogue's changes are tool approvals the person confirms, like the assistant's.
"""

import io
import json
import threading
import time
import uuid
import wave
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog, AuditOutcome
from smriti_backend.conversations.models import Conversation
from smriti_backend.remote_asr.service import bootstrap_token
from smriti_backend.voice import router as voice_router
from smriti_backend.voice.broker import CommandBroker

from .conftest import MakeActor

pytestmark = pytest.mark.integration
TOKEN = "swt_test_voice_" + "v" * 40
WORKER = {"Authorization": f"Bearer {TOKEN}"}
SAID = "रिकॉर्डिंग बंद करो"


def wav(seconds: float = 1.0, rate: int = 16000, channels: int = 1) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(range(7, 9)) * int(seconds * rate * channels))
    return out.getvalue()


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> CommandBroker:
    fresh = CommandBroker()
    monkeypatch.setattr(voice_router, "get_broker", lambda: fresh)
    return fresh


@pytest.fixture
def token(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        assert bootstrap_token(db, TOKEN) == "created"


class Recognizer(threading.Thread):
    """A stand-in for the R730 recognizer: claims through the API, answers `reply`."""

    def __init__(self, client: TestClient, reply: str | None, delay: float = 0.0) -> None:
        super().__init__(daemon=True)
        self.client, self.reply, self.delay = client, reply, delay
        self.audio: bytes | None = None

    def run(self) -> None:
        import base64

        r = self.client.post("/worker/voice-commands/claim", params={"wait": 5}, headers=WORKER)
        if r.status_code != 200:
            return
        got = r.json()
        self.audio = base64.b64decode(got["audio"])
        time.sleep(self.delay)
        if self.reply is not None:
            self.client.post(
                f"/worker/voice-commands/{got['id']}/result",
                json={"text": self.reply, "recognize_ms": 321, "model": "test-model"},
                headers=WORKER,
            )


def wake(client: TestClient) -> None:
    """The recognizer asks once (nothing waiting), so it counts as available."""
    assert (
        client.post(
            "/worker/voice-commands/claim", params={"wait": 0.01}, headers=WORKER
        ).status_code
        == 204
    )


def ask(client: TestClient, headers: dict[str, str], body: bytes, **params: Any) -> Any:  # noqa: ANN401
    return client.post(
        "/voice/commands",
        content=body,
        params=params,
        headers={**headers, "Content-Type": "audio/wav"},
    )


def test_a_command_goes_to_the_on_prem_recognizer_in_memory_and_nothing_is_kept(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    broker: CommandBroker,
    token: None,
) -> None:
    alice = make_actor("alice")
    status = client.get("/voice/status", headers=alice.headers).json()
    assert status["enabled"] and not status["available"]
    wake(client)
    assert client.get("/voice/status", headers=alice.headers).json()["available"]

    body = wav(1.5)
    rec = Recognizer(client, SAID)
    rec.start()
    r = ask(client, alice.headers, body, expect="nothing")
    rec.join(5)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["heard"] == {"intent": "stop_recording", "slots": {}}
    assert out["text"] == SAID and out["model"] == "test-model" and out["recognize_ms"] == 321
    assert out["total_ms"] >= 0 and out["wait_ms"] is not None
    with wave.open(io.BytesIO(body)) as w:
        assert rec.audio == w.readframes(w.getnframes())  # the samples, nothing else
    assert broker.waiting() == 0

    with sessions() as db:
        rows = db.scalars(select(AuditLog).where(AuditLog.resource_type == "voice_command")).all()
        assert {r.outcome for r in rows} == {AuditOutcome.SUCCESS}
        mine = next(r for r in rows if r.actor_user_id == alice.id)
        assert mine.details["intent"] == "stop_recording" and mine.details["seconds"] == 1.5
        # The words were never stored anywhere.
        tables = db.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname='public'")
        ).scalars()
        for table in tables:
            hit = db.execute(
                text(f'SELECT 1 FROM "{table}" t WHERE t::text LIKE :w LIMIT 1'), {"w": f"%{SAID}%"}
            ).first()
            assert hit is None, table


def test_during_a_recording_only_smriti_stop_recording_is_heard(
    client: TestClient, make_actor: MakeActor, broker: CommandBroker, token: None
) -> None:
    alice = make_actor("alice")
    wake(client)
    for said, intent, shown in (
        ("Smriti, stop recording", "stop_recording", True),
        ("let us look at the budget", "ignored", False),
    ):
        rec = Recognizer(client, said)
        rec.start()
        out = ask(client, alice.headers, wav(), recording="true").json()
        rec.join(5)
        assert out["heard"]["intent"] == intent
        assert (out["text"] == said) is shown


def test_refusals_are_plain_and_audited(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    broker: CommandBroker,
    token: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = make_actor("alice")
    # Recognizer offline.
    r = ask(client, alice.headers, wav())
    assert r.status_code == 503 and "type instead" in r.json()["detail"]
    wake(client)
    # Not a 16 kHz mono WAV, too long, too short.
    assert ask(client, alice.headers, wav(rate=44100)).status_code == 422
    assert ask(client, alice.headers, wav(channels=2)).status_code == 422
    assert ask(client, alice.headers, b"not audio").status_code == 422
    assert ask(client, alice.headers, wav(11)).status_code == 422
    assert ask(client, alice.headers, wav(0.1)).status_code == 422
    assert broker.waiting() == 0
    # The recognizer took it but never answered: the person is not kept waiting forever.
    from smriti_backend.settings import get_settings

    monkeypatch.setattr(get_settings(), "voice_command_timeout_seconds", 0.5)
    rec = Recognizer(client, None)
    rec.start()
    r = ask(client, alice.headers, wav())
    rec.join(5)
    assert r.status_code == 504 and "try again" in r.json()["detail"]
    with sessions() as db:
        failed = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "voice_command", AuditLog.outcome == AuditOutcome.FAILED
            )
        ).all()
        reasons = {json.dumps(f.details, sort_keys=True) for f in failed}
        assert any("recognizer_unavailable" in x for x in reasons) and any(
            "timeout" in x for x in reasons
        )
    # A worker without the token cannot claim.
    assert client.post("/worker/voice-commands/claim", params={"wait": 0.01}).status_code == 401
    # Voice off in Settings.
    assert (
        client.put(
            "/me/preferences", json={"voice_enabled": False}, headers=alice.headers
        ).status_code
        == 200
    )
    assert client.get("/me/preferences", headers=alice.headers).json()["voice_enabled"] is False
    status = client.get("/voice/status", headers=alice.headers).json()
    assert not status["enabled"] and "Settings" in status["reason"]
    assert ask(client, alice.headers, wav()).status_code == 409


def test_the_dialogue_starts_a_recording_only_after_confirmation(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    broker: CommandBroker,
    token: None,
) -> None:
    alice = make_actor("alice")
    r = client.post(
        "/voice/actions",
        json={
            "tool": "start_recording",
            "arguments": {"title": "Voice sync", "meeting_type": "in_room"},
        },
        headers=alice.headers,
    )
    assert r.status_code == 200, r.text
    card = r.json()
    assert card["status"] == "awaiting_confirmation" and "Voice sync" in card["title"]
    with sessions() as db:
        assert db.scalar(select(Conversation).where(Conversation.title == "Voice sync")) is None
    done = client.post(
        f"/approvals/{card['approval_id']}/decision",
        json={"decision": "approve"},
        headers=alice.headers,
    )
    assert done.status_code == 200, done.text
    with sessions() as db:
        made = db.scalar(select(Conversation).where(Conversation.title == "Voice sync"))
        assert made is not None and made.owner_id == alice.id
    # Only the dialogue's own tools; the rest go through the assistant.
    other = client.post(
        "/voice/actions",
        json={"tool": "share_meeting", "arguments": {"conversation_id": str(uuid.uuid4())}},
        headers=alice.headers,
    )
    assert other.status_code == 422
