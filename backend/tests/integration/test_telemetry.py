"""Telemetry: written in the background, never on the request's time; edits
carry before/after text and their edit distance; events about a conversation
the user cannot see are dropped; the admin console can list them."""

import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.telemetry import Event, EventType, TelemetryWriter, get_telemetry
from smriti_backend.telemetry.models import TelemetryEvent
from smriti_backend.telemetry.writer import MAX_TEXT_CHARS

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration


class GatedSessions:
    """A sessionmaker whose transactions wait for `gate` (a stuck database) or fail."""

    def __init__(self, real: sessionmaker[Session]) -> None:
        self.real = real
        self.gate = threading.Event()
        self.gate.set()
        self.fail = False
        self.waiting = threading.Event()

    def begin(self) -> AbstractContextManager[Session]:
        self.waiting.set()
        self.gate.wait()
        if self.fail:
            raise ConnectionError("database unreachable")
        return self.real.begin()


@pytest.fixture
def writer(sessions: sessionmaker[Session]) -> Iterator[TelemetryWriter]:
    w = TelemetryWriter(sessions, flush_seconds=0.05, batch_size=1000, max_buffer=1000)
    yield w
    w.stop()


@pytest.fixture
def client_with(client: TestClient, writer: TelemetryWriter) -> TestClient:
    client.app.dependency_overrides[get_telemetry] = lambda: writer  # type: ignore[attr-defined]
    return client


def stored(sessions: sessionmaker[Session]) -> list[TelemetryEvent]:
    with sessions() as session:
        return list(session.scalars(select(TelemetryEvent).order_by(TelemetryEvent.occurred_at)))


def create(client: TestClient, actor: Actor) -> str:
    response = client.post(
        "/conversations", json={"title": "Sync", "meeting_type": "in_room"}, headers=actor.headers
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_edits_are_stored_with_before_after_and_edit_distance(
    sessions: sessionmaker[Session], writer: TelemetryWriter
) -> None:
    writer.emit(
        Event(
            EventType.SUMMARY_ITEM_EDITED, None, before="Launch in March.", after="Launch in April."
        )
    )
    writer.emit(Event(EventType.ANSWER_COPIED, None, properties={"chars": 120}))
    writer.emit(
        Event(EventType.TRANSCRIPT_EDITED, None, before="x" * (MAX_TEXT_CHARS + 5), after="y")
    )

    assert writer.flush() == 3

    edit, copied, long_edit = stored(sessions)
    assert (edit.before_text, edit.after_text, edit.edit_distance) == (
        "Launch in March.",
        "Launch in April.",
        4,  # March -> April: four letters substituted
    )
    assert (copied.edit_distance, copied.properties) == (None, {"chars": 120})
    assert len(long_edit.before_text or "") == MAX_TEXT_CHARS
    assert long_edit.properties == {"text_truncated_at": MAX_TEXT_CHARS}


def test_requests_never_wait_for_a_stuck_database(
    client_with: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    writer: TelemetryWriter,
) -> None:
    alice = make_actor("alice")
    gated = GatedSessions(sessions)
    writer._sessions = gated  # type: ignore[assignment]
    gated.gate.clear()  # the database hangs

    # Prime: the background flusher picks up an event and gets stuck writing it.
    writer.emit(Event(EventType.QUESTION_ASKED, alice.id))
    try:
        assert gated.waiting.wait(30)
        timings = []
        for i in range(20):
            started = time.perf_counter()
            response = client_with.post(
                "/telemetry/events",
                json={"type": "answer_copied", "properties": {"i": i}},
                headers=alice.headers,
            )
            timings.append(time.perf_counter() - started)
            assert response.status_code == 202
            assert response.json() == {"accepted": True}

        # The write stays stuck throughout, so a request that waited for it would not return.
        # The median: one slow first request on a busy machine says nothing about waiting.
        assert sorted(timings)[len(timings) // 2] < 0.5
        assert max(timings) < 10
        assert writer.pending() == 20
    finally:
        gated.gate.set()  # the database is back (also after a failure: closing waits for it)
    writer.flush()
    deadline = time.monotonic() + 5
    while len(stored(sessions)) < 21 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(stored(sessions)) == 21


def test_a_full_buffer_drops_instead_of_waiting(sessions: sessionmaker[Session]) -> None:
    gated = GatedSessions(sessions)
    gated.gate.clear()
    w = TelemetryWriter(gated, flush_seconds=3600, batch_size=10_000, max_buffer=3)  # type: ignore[arg-type]

    results = [w.emit(Event(EventType.ANSWER_COPIED, None)) for _ in range(5)]

    assert results == [True, True, True, False, False]
    assert w.stats.dropped_full == 2
    gated.gate.set()
    w.stop()


def test_a_failed_write_keeps_the_events_for_the_next_flush(
    sessions: sessionmaker[Session],
) -> None:
    gated = GatedSessions(sessions)
    gated.fail = True
    w = TelemetryWriter(gated, flush_seconds=3600, batch_size=10_000)  # type: ignore[arg-type]
    w.emit(Event(EventType.SUMMARY_ACCEPTED, None))

    assert w.flush() == 0  # no exception reaches the caller
    assert (w.stats.failed_flushes, w.pending()) == (1, 1)
    gated.fail = False
    assert w.flush() == 1
    w.stop()


def test_shutdown_writes_what_is_buffered(sessions: sessionmaker[Session]) -> None:
    w = TelemetryWriter(sessions, flush_seconds=3600, batch_size=10_000)
    w.emit(Event(EventType.APPROVAL_DECIDED, None, properties={"decision": "approved"}))

    w.stop()

    assert [e.event_type for e in stored(sessions)] == [EventType.APPROVAL_DECIDED]


def test_events_about_conversations_the_user_cannot_see_are_dropped(
    client_with: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    writer: TelemetryWriter,
) -> None:
    alice, mallory = make_actor("alice"), make_actor("mallory")
    cid = create(client_with, alice)
    body = {
        "type": "summary_item_edited",
        "conversation_id": cid,
        "resource_type": "summary_item",
        "resource_id": "i1",
        "before": "Send the deck.",
        "after": "Send the deck by Friday.",
    }

    assert (
        client_with.post("/telemetry/events", json=body, headers=alice.headers).status_code == 202
    )
    assert (
        client_with.post("/telemetry/events", json=body, headers=mallory.headers).status_code == 202
    )
    writer.flush()

    [event] = stored(sessions)
    assert (event.user_id, str(event.conversation_id)) == (alice.id, cid)
    assert event.edit_distance == len(" by Friday")
    assert writer.stats.dropped_no_access == 1


def test_unknown_event_types_are_rejected(client_with: TestClient, make_actor: MakeActor) -> None:
    alice = make_actor("alice")
    response = client_with.post(
        "/telemetry/events", json={"type": "made_up"}, headers=alice.headers
    )
    assert response.status_code == 422


def test_admin_console_lists_events_and_snapshots(
    client_with: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    writer: TelemetryWriter,
) -> None:
    alice, admin = make_actor("alice"), make_actor("root", Role.ADMIN)
    writer.emit(Event(EventType.QUESTION_ASKED, alice.id, properties={"q": "what was decided?"}))
    writer.emit(Event(EventType.ANSWER_COPIED, alice.id))
    writer.flush()
    snapshot_id = uuid.uuid4()
    with sessions.begin() as session:
        session.add(
            LLMSnapshot(
                id=snapshot_id, purpose="summarize.extract", template_name="summary.extract",
                template_version=2, provider="ollama", model="qwen2.5:7b", endpoint="http://127.0.0.1:11434/v1",
                params={}, messages=[{"role": "user", "content": "hi"}], context=[],
                latency_ms=1200, status=SnapshotStatus.OK, output="{}",
            )
        )  # fmt: skip

    assert client_with.get("/admin/events", headers=alice.headers).status_code == 403
    events = client_with.get("/admin/events", headers=admin.headers).json()
    assert [e["event_type"] for e in events] == ["answer_copied", "question_asked"]
    only = client_with.get(
        "/admin/events", params={"event_type": "question_asked"}, headers=admin.headers
    )
    # Free text in properties is meeting content: redacted in the admin API.
    assert [e["properties"] for e in only.json()] == [{"q": "[redacted]"}]
    one = client_with.get(f"/admin/events/{events[0]['id']}", headers=admin.headers)
    assert one.status_code == 200
    stats = client_with.get("/admin/telemetry/stats", headers=admin.headers).json()
    assert (stats["written"], stats["pending"]) == (2, 0)

    listed = client_with.get("/admin/snapshots", headers=admin.headers).json()
    assert [s["id"] for s in listed] == [str(snapshot_id)]
    assert "messages" not in listed[0]  # the list stays light
    detail = client_with.get(f"/admin/snapshots/{snapshot_id}", headers=admin.headers).json()
    # No conversation, so no break-glass grant can open it: metadata only.
    assert detail["messages"] == "[redacted]" and detail["output"] == "[redacted]"
    assert (detail["messages_chars"], detail["output_chars"], detail["redacted"]) == (2, 2, True)
    assert (detail["model"], detail["template_version"]) == ("qwen2.5:7b", 2)
    assert (
        client_with.get(f"/admin/snapshots/{uuid.uuid4()}", headers=admin.headers).status_code
        == 404
    )
    with sessions() as session:
        kinds = {
            a.resource_type
            for a in session.scalars(select(AuditLog).where(AuditLog.actor_user_id == admin.id))
        }
    assert {"telemetry_event", "llm_snapshot"} <= kinds
