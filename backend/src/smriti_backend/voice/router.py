"""Voice commands API (plans 18.9-18.13).

The person's side:
- `GET /voice/status`: whether voice is on for them and the recognizer is there.
- `POST /voice/commands` (raw 16 kHz mono 16-bit WAV, at most VOICE_COMMAND_MAX_SECONDS;
  `expect` = what the app just asked, `recording` = a recording is running): the audio
  goes, in memory only, to the organization's on-prem recognizer (never the browser's or
  a cloud one); the reply is the text and what the rules understood (`voice.intents`).
  Requests the rules do not cover are `assistant`: the app sends the text to the Smriti
  Assistant like a typed message.
- `POST /voice/actions`: the voice dialogue's own changes (start or stop a recording),
  proposed through the tool registry like the assistant's (risk level, kill switch,
  approval the person confirms, audit), without an LLM step, so a "yes" acts at once.

The recognizer's side (`/worker/voice-commands/*`, the Indic worker host's service token):
claim (a long request that waits for a command), result, fail.

Nothing of the audio or the words is stored or logged: the audit entries and the
`VOICE COMMAND` log line hold numbers, the intent and the outcome only.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import threading
import time
import uuid
import wave
from collections import defaultdict, deque
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from smriti_backend.api.deps import AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.home.preferences import get_preferences
from smriti_backend.remote_asr.api import Token
from smriti_backend.voice.broker import get_broker
from smriti_backend.voice.intents import Expect, understand

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/voice", tags=["voice"])
worker_router = APIRouter(prefix="/worker/voice-commands", tags=["remote worker"])

SAMPLE_RATE = 16000
# The voice dialogue's own tools; everything else goes through the assistant's planner.
VOICE_TOOLS = {"start_recording", "stop_recording"}


class StatusOut(BaseModel):
    enabled: bool  # VOICE_COMMANDS and the person's own setting
    available: bool  # the on-prem recognizer asked for work recently
    max_seconds: float
    reason: str | None = None


class HeardOut(BaseModel):
    intent: str
    slots: dict[str, str] = {}


class CommandOut(BaseModel):
    text: str
    heard: HeardOut
    model: str | None = None
    # Where the time went (ms): waiting for the recognizer, recognizing, the whole request.
    wait_ms: int | None = None
    recognize_ms: int | None = None
    total_ms: int


class ActionIn(BaseModel):
    tool: str
    arguments: dict[str, Any] = {}
    page: str | None = Field(default=None, max_length=300)


def _voice_on(db: DbSession, user: CurrentUser, settings: AppSettings) -> str | None:
    """Why voice is off for this person, or None."""
    if not settings.voice_commands:
        return "Voice commands are switched off for this installation."
    row = get_preferences(db, user.id)
    if row is not None and not row.voice_enabled:
        return "Voice is turned off in your Settings."
    return None


@router.get("/status", response_model=StatusOut)
def voice_status(user: CurrentUser, db: DbSession, settings: AppSettings) -> StatusOut:
    off = _voice_on(db, user, settings)
    available = get_broker().alive(user.organization_id, settings.voice_recognizer_alive_seconds)
    reason = off or (None if available else "The speech recognizer is not available right now.")
    return StatusOut(
        enabled=off is None,
        available=available,
        max_seconds=settings.voice_command_max_seconds,
        reason=reason,
    )


class _Rate:
    """Commands per person per hour (in memory: the API is one process)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._times: dict[uuid.UUID, deque[float]] = defaultdict(deque)

    def allow(self, user_id: uuid.UUID, limit: int) -> bool:
        now = time.monotonic()
        with self._lock:
            times = self._times[user_id]
            while times and now - times[0] > 3600:
                times.popleft()
            if len(times) >= limit:
                return False
            times.append(now)
            return True


_rate = _Rate()


def pcm_of(body: bytes, max_seconds: float) -> bytes:
    """The samples of a 16 kHz mono 16-bit WAV, or ValueError with a plain reason."""
    try:
        with wave.open(io.BytesIO(body)) as w:
            if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
                raise ValueError("send 16 kHz mono 16-bit WAV")
            frames = w.getnframes()
            if frames > max_seconds * SAMPLE_RATE:
                raise ValueError(f"a command is at most {max_seconds:g} seconds")
            if frames < SAMPLE_RATE // 5:
                raise ValueError("nothing was heard")
            return w.readframes(frames)
    except (wave.Error, EOFError) as exc:
        raise ValueError("send 16 kHz mono 16-bit WAV") from exc


def _audit(
    factory: SessionFactory,
    user_id: uuid.UUID | None,
    outcome: AuditOutcome,
    details: dict[str, Any],
    request: Request | None,
    resource_id: object | None = None,
) -> None:
    record_now(
        factory,
        actor_id=user_id,
        action=AuditAction.CREATE,
        resource_type="voice_command",
        resource_id=resource_id,
        outcome=outcome,
        details=details,
        request=request,
    )


@router.post("/commands", response_model=CommandOut)
async def voice_command(
    request: Request,
    user: CurrentUser,
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    expect: Annotated[Expect, Query()] = Expect.NOTHING,
    recording: Annotated[bool, Query()] = False,
) -> CommandOut:
    started = time.monotonic()
    off = _voice_on(db, user, settings)
    org, user_id = user.organization_id, user.id
    db.close()  # no database connection is held while the recognizer works
    if off:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=off)
    if not _rate.allow(user_id, settings.voice_commands_per_user_per_hour):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many voice commands; try again later."
        )
    broker = get_broker()
    if not broker.alive(org, settings.voice_recognizer_alive_seconds):
        await run_in_threadpool(
            _audit,
            factory,
            user_id,
            AuditOutcome.FAILED,
            {"reason": "recognizer_unavailable"},
            request,
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Voice is not available right now: the speech recognizer is offline. "
                "You can type instead."
            ),
        )
    try:
        pcm = pcm_of(await request.body(), settings.voice_command_max_seconds)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    seconds = round(len(pcm) / 2 / SAMPLE_RATE, 2)
    cmd = broker.submit(org, pcm)
    del pcm
    cmd = await run_in_threadpool(broker.wait, cmd, settings.voice_command_timeout_seconds)
    total_ms = int((time.monotonic() - started) * 1000)
    wait_ms = int((cmd.claimed_at - cmd.queued_at) * 1000) if cmd.claimed_at else None
    numbers = {
        "seconds": seconds,
        "total_ms": total_ms,
        "wait_ms": wait_ms,
        "recognize_ms": cmd.recognize_ms,
        "model": cmd.model,
    }
    if cmd.text is None:
        await run_in_threadpool(
            _audit,
            factory,
            user_id,
            AuditOutcome.FAILED,
            {**numbers, "error": cmd.error},
            request,
            cmd.id,
        )
        logger.info("VOICE COMMAND %s", json.dumps({**numbers, "outcome": cmd.error}))
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT
            if cmd.error == "timeout"
            else status.HTTP_502_BAD_GATEWAY,
            detail="I could not hear that clearly in time. Please try again, or type.",
        )
    heard = understand(cmd.text, expect, recording=recording)
    total_ms = int((time.monotonic() - started) * 1000)
    numbers["total_ms"] = total_ms
    details = {
        **numbers,
        "intent": heard.intent.value,
        "expect": expect.value,
        "recording": recording,
        "words": len(cmd.text.split()),
    }
    await run_in_threadpool(
        _audit, factory, user_id, AuditOutcome.SUCCESS, details, request, cmd.id
    )
    logger.info("VOICE COMMAND %s", json.dumps(details))
    if heard.intent.value == "ignored":
        # During a recording, anything but "Smriti, stop recording": not even shown.
        return CommandOut(
            text="",
            heard=HeardOut(intent="ignored"),
            model=cmd.model,
            wait_ms=wait_ms,
            recognize_ms=cmd.recognize_ms,
            total_ms=total_ms,
        )
    return CommandOut(
        text=cmd.text,
        heard=HeardOut(intent=heard.intent.value, slots=heard.slots),
        model=cmd.model,
        wait_ms=wait_ms,
        recognize_ms=cmd.recognize_ms,
        total_ms=total_ms,
    )


@router.post("/actions")
def voice_action(
    body: ActionIn,
    user: CurrentUser,
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
) -> dict[str, Any]:
    """Propose one of the voice dialogue's changes: a tool approval the person confirms
    (spoken and on screen), traced as an agent run (purpose `assistant.voice`)."""
    from smriti_backend.agent.harness import AgentSession, AgentStopped
    from smriti_backend.agent.models import StepStatus
    from smriti_backend.assistant import views
    from smriti_backend.assistant.actor import actions_this_hour, plain_error
    from smriti_backend.llm import get_gateway
    from smriti_backend.llm.client import AIDisabledError

    if body.tool not in VOICE_TOOLS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="not a voice action")
    off = _voice_on(db, user, settings)
    if off:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=off)
    if actions_this_hour(db, user.id) >= settings.assistant_actions_per_user_per_hour:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many changes asked for this hour."
        )
    sessions = factory
    try:
        session = AgentSession.start(
            sessions,
            get_gateway(),
            user_id=user.id,
            purpose="assistant.voice",
            goal=f"voice: {body.tool}",
        )
    except AIDisabledError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except AgentStopped as stop:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail=stop.message) from stop
    done = session.call_tool(body.tool, body.arguments, decided_by=None)
    session.finish()
    action: dict[str, Any] = {
        "tool": body.tool,
        "risk": "write",
        "arguments": body.arguments,
        "status": "refused",
        "approval_id": None,
        "error": None,
        "result": None,
    }
    if done.status == StepStatus.AWAITING_APPROVAL:
        action["status"], action["approval_id"] = "awaiting_confirmation", str(done.approval_id)
    else:
        action["error"] = plain_error(done.error)
    return views.action_outs(db, user, [action])[0].model_dump()


@worker_router.post("/claim", responses={204: {"description": "nothing to do"}})
def claim_command(
    token: Token,
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    wait: Annotated[float | None, Query(gt=0, le=60)] = None,
) -> Any:  # noqa: ANN401
    org, token_id = token.organization_id, token.id
    db.close()  # the wait holds no database connection
    broker = get_broker()
    cmd = broker.claim(org, wait or settings.voice_command_claim_wait_seconds)
    if cmd is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    audio = broker.take_audio(cmd)
    record_now(
        factory,
        actor_id=None,
        action=AuditAction.READ,
        resource_type="voice_command",
        resource_id=cmd.id,
        outcome=AuditOutcome.SUCCESS,
        details={"service_token": str(token_id), "bytes": len(audio)},
    )
    return {
        "id": str(cmd.id),
        "sample_rate": SAMPLE_RATE,
        "audio": base64.b64encode(audio).decode(),
    }


class ResultIn(BaseModel):
    text: str = Field(max_length=2000)
    recognize_ms: int = Field(ge=0)
    model: str = Field(max_length=100)


class FailIn(BaseModel):
    error_type: str = Field(max_length=100)


@worker_router.post("/{command_id}/result", status_code=status.HTTP_204_NO_CONTENT)
def command_result(command_id: uuid.UUID, body: ResultIn, token: Token) -> None:
    if not get_broker().finish(
        command_id,
        token.organization_id,
        text=body.text,
        recognize_ms=body.recognize_ms,
        model=body.model,
    ):
        raise HTTPException(status.HTTP_410_GONE, detail="the person stopped waiting")


@worker_router.post("/{command_id}/fail", status_code=status.HTTP_204_NO_CONTENT)
def command_fail(command_id: uuid.UUID, body: FailIn, token: Token) -> None:
    get_broker().finish(command_id, token.organization_id, error=body.error_type)
