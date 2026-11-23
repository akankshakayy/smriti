"""The telemetry writer: `emit` only appends to an in-memory buffer; a background
thread writes batches to the database.

A request never waits on telemetry: `emit` takes a lock for an append and
returns. If the buffer is full (the database has been unreachable for a while),
the event is dropped and counted, never waited for. Everything that costs time
happens in the flusher: edit distances, the access check of events a client
reported about a conversation (CLAUDE.md rule 4: an event naming a conversation
the user cannot see is dropped), and the insert. A failed flush keeps the
events for the next one, within the buffer limit.
"""

import logging
import threading
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from rapidfuzz.distance import Levenshtein
from sqlalchemy import insert, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.db import get_sessionmaker
from smriti_backend.settings import get_settings
from smriti_backend.telemetry.events import EDIT_EVENTS, EventType
from smriti_backend.telemetry.models import TelemetryEvent

logger = logging.getLogger(__name__)

# Longest before/after text kept (and compared); longer text is cut.
MAX_TEXT_CHARS = 20_000


@dataclass(frozen=True)
class Event:
    type: EventType
    user_id: uuid.UUID | None
    conversation_id: uuid.UUID | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    before: str | None = None
    after: str | None = None
    properties: dict[str, Any] = field(default_factory=dict)
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # Reported by a client: only kept if the user may see the conversation.
    check_access: bool = False


@dataclass
class Stats:
    emitted: int = 0
    written: int = 0
    dropped_full: int = 0
    dropped_no_access: int = 0
    failed_flushes: int = 0


def _clip(text: str | None) -> str | None:
    return text[:MAX_TEXT_CHARS] if text is not None else None


def row_of(event: Event) -> dict[str, Any]:
    before, after = _clip(event.before), _clip(event.after)
    distance = None
    if event.type in EDIT_EVENTS and before is not None and after is not None:
        distance = Levenshtein.distance(before, after)
    properties = dict(event.properties)
    if (event.before and len(event.before) > MAX_TEXT_CHARS) or (
        event.after and len(event.after) > MAX_TEXT_CHARS
    ):
        properties["text_truncated_at"] = MAX_TEXT_CHARS
    return {
        "id": uuid.uuid4(),
        "event_type": event.type,
        "occurred_at": event.occurred_at,
        "user_id": event.user_id,
        "conversation_id": event.conversation_id,
        "resource_type": event.resource_type,
        "resource_id": event.resource_id,
        "before_text": before,
        "after_text": after,
        "edit_distance": distance,
        "properties": properties,
    }


class TelemetryWriter:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        flush_seconds: float = 1.0,
        batch_size: int = 200,
        max_buffer: int = 10_000,
    ) -> None:
        self._sessions = sessions
        self._flush_seconds = flush_seconds
        self._batch_size = batch_size
        self._max_buffer = max_buffer
        self._buffer: deque[Event] = deque()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._flushing = threading.Lock()
        self._thread: threading.Thread | None = None
        self.stats = Stats()

    # --- the request side: never blocks ------------------------------------------

    def emit(self, event: Event) -> bool:
        """Queue an event. Returns False if it was dropped (buffer full)."""
        with self._lock:
            if len(self._buffer) >= self._max_buffer:
                self.stats.dropped_full += 1
                return False
            self._buffer.append(event)
            self.stats.emitted += 1
            full = len(self._buffer) >= self._batch_size
        if self._thread is None:
            self.start()
        if full:
            self._wake.set()
        return True

    # --- the background side -----------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="telemetry-writer", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Flush what is buffered and stop the thread (at shutdown)."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
        self.flush()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self._flush_seconds)
            self._wake.clear()
            self.flush()

    def pending(self) -> int:
        with self._lock:
            return len(self._buffer)

    def flush(self) -> int:
        """Write everything buffered now. Returns how many events were stored."""
        with self._flushing:
            with self._lock:
                batch = list(self._buffer)
                self._buffer.clear()
            if not batch:
                return 0
            try:
                stored = self._write(batch)
            except Exception:
                self.stats.failed_flushes += 1
                logger.exception("telemetry: could not write %d event(s); will retry", len(batch))
                with self._lock:
                    room = self._max_buffer - len(self._buffer)
                    kept = batch[-room:] if room > 0 else []
                    self.stats.dropped_full += len(batch) - len(kept)
                    self._buffer.extendleft(reversed(kept))
                return 0
            self.stats.written += stored
            return stored

    def _write(self, batch: list[Event]) -> int:
        with self._sessions.begin() as session:
            allowed = self._accessible(session, batch)
            # A meeting deleted since the event was buffered: drop the event (it
            # would also fail the whole batch on the foreign key, forever).
            mentioned = {e.conversation_id for e in batch if e.conversation_id is not None}
            existing = (
                set(session.scalars(select(Conversation.id).where(Conversation.id.in_(mentioned))))
                if mentioned
                else set()
            )
            rows = [
                row_of(e)
                for e in batch
                if (not e.check_access or allowed(e))
                and (e.conversation_id is None or e.conversation_id in existing)
            ]
            self.stats.dropped_no_access += len(batch) - len(rows)
            if rows:
                session.execute(insert(TelemetryEvent), rows)
            return len(rows)

    @staticmethod
    def _accessible(session: Session, batch: list[Event]) -> Callable[[Event], bool]:
        """A check: may each client-reported event's user see its conversation?"""
        wanted: dict[uuid.UUID, set[uuid.UUID]] = {}
        for e in batch:
            if e.check_access and e.conversation_id is not None and e.user_id is not None:
                wanted.setdefault(e.user_id, set()).add(e.conversation_id)
        visible: set[tuple[uuid.UUID, uuid.UUID]] = set()
        for user_id, ids in wanted.items():
            user = session.get(User, user_id)
            if user is None or not user.is_active:
                continue
            stmt = select(Conversation.id).where(Conversation.id.in_(ids))
            for cid in session.scalars(restrict_to_accessible(stmt, user, Conversation.id)):
                visible.add((user_id, cid))

        def allowed(e: Event) -> bool:
            if e.user_id is None:
                return False
            return e.conversation_id is None or (e.user_id, e.conversation_id) in visible

        return allowed


@lru_cache
def get_telemetry() -> TelemetryWriter:
    s = get_settings()
    return TelemetryWriter(
        get_sessionmaker(),
        flush_seconds=s.telemetry_flush_seconds,
        batch_size=s.telemetry_batch_size,
        max_buffer=s.telemetry_max_buffer,
    )
