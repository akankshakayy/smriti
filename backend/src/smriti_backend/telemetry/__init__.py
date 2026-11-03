"""Product telemetry (CLAUDE.md, "Harness engineering"): what people do with the
output (edits, acceptances, copies, questions, approvals), written in the
background so it never slows down a request. Not the audit log: audit is the
compliance record of access; telemetry measures quality."""

from smriti_backend.telemetry.events import EDIT_EVENTS, EventType
from smriti_backend.telemetry.writer import Event, TelemetryWriter, get_telemetry

__all__ = ["EDIT_EVENTS", "Event", "EventType", "TelemetryWriter", "get_telemetry"]
