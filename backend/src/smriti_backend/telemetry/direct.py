"""Telemetry for processes without a request to protect (the worker): each event
is written at once, in its own transaction, apart from the job's. A failed
write is logged and dropped; it never fails or rolls back the job."""

import logging
from typing import Protocol

from sqlalchemy import insert
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.telemetry.models import TelemetryEvent
from smriti_backend.telemetry.writer import Event, row_of

logger = logging.getLogger(__name__)


class TelemetrySink(Protocol):
    def emit(self, event: Event) -> bool: ...


class DirectTelemetry:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def emit(self, event: Event) -> bool:
        try:
            with self._sessions.begin() as session:
                session.execute(insert(TelemetryEvent), [row_of(event)])
        except Exception:
            logger.exception("telemetry: could not write %s; dropped", event.type.value)
            return False
        return True
