"""POST /telemetry/events: what the web app saw a person do (copied an answer,
accepted a summary, edited a line). Answers 202 at once; the event is written in
the background, and dropped there if it names a conversation the user cannot see."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.telemetry.events import EventType
from smriti_backend.telemetry.writer import MAX_TEXT_CHARS, Event, TelemetryWriter, get_telemetry

router = APIRouter(tags=["telemetry"])

Telemetry = Annotated[TelemetryWriter, Depends(get_telemetry)]


class EventIn(BaseModel):
    type: EventType
    conversation_id: uuid.UUID | None = None
    resource_type: str | None = Field(default=None, max_length=50)
    resource_id: str | None = Field(default=None, max_length=100)
    # Edits only: the text before and after.
    before: str | None = Field(default=None, max_length=4 * MAX_TEXT_CHARS)
    after: str | None = Field(default=None, max_length=4 * MAX_TEXT_CHARS)
    properties: dict[str, Any] = Field(default_factory=dict, max_length=50)


class Accepted(BaseModel):
    accepted: bool


@router.post("/telemetry/events", response_model=Accepted, status_code=status.HTTP_202_ACCEPTED)
def post_event(body: EventIn, user: CurrentUser, telemetry: Telemetry) -> Accepted:
    """Queue an event; never waits on the database."""
    accepted = telemetry.emit(
        Event(
            type=body.type,
            user_id=user.id,
            conversation_id=body.conversation_id,
            resource_type=body.resource_type,
            resource_id=body.resource_id,
            before=body.before,
            after=body.after,
            properties=body.properties,
            check_access=True,
        )
    )
    return Accepted(accepted=accepted)
