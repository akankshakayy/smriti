"""Command audio handed from a person's request to the on-prem recognizer, in memory.

A voice command is a few seconds of 16 kHz mono 16-bit audio. The person's request
(`POST /voice/commands`) puts it here and waits; the recognizer on the R730 host
(`python -m smriti_worker voice-commands`) holds a long request open (`claim`), takes it,
and posts the text back (`finish`). The audio lives only in this process's memory, for
at most the request's timeout: it is never written to disk, the database or a log, and it
is dropped as soon as it is claimed or given up on.

The API runs as one process (`ops.supervisor`: a single uvicorn), so one broker sees
every command. Each organization's commands go only to its own recognizer (its token).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Command:
    id: uuid.UUID
    organization_id: uuid.UUID
    audio: bytes | None  # None once claimed: the recognizer has it, we do not keep it
    queued_at: float
    claimed_at: float | None = None
    text: str | None = None
    error: str | None = None
    recognize_ms: int | None = None
    model: str | None = None
    done: threading.Event = field(default_factory=threading.Event)


class CommandBroker:
    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._queues: dict[uuid.UUID, deque[Command]] = {}
        self._open: dict[uuid.UUID, Command] = {}
        self._seen: dict[uuid.UUID, float] = {}  # organization -> last claim (monotonic)

    # The person's side.
    def submit(self, organization_id: uuid.UUID, audio: bytes) -> Command:
        cmd = Command(uuid.uuid4(), organization_id, audio, time.monotonic())
        with self._lock:
            self._queues.setdefault(organization_id, deque()).append(cmd)
            self._open[cmd.id] = cmd
            self._lock.notify_all()
        return cmd

    def wait(self, cmd: Command, timeout: float) -> Command:
        """The command with its text or error; on timeout it is withdrawn (audio dropped)."""
        if not cmd.done.wait(timeout):
            with self._lock:
                queue = self._queues.get(cmd.organization_id)
                if queue and cmd in queue:
                    queue.remove(cmd)
                cmd.audio = None
                cmd.error = cmd.error or "timeout"
                self._open.pop(cmd.id, None)
        return cmd

    # The recognizer's side.
    def claim(self, organization_id: uuid.UUID, wait: float) -> Command | None:
        """The oldest waiting command of this organization, waiting up to `wait` seconds."""
        deadline = time.monotonic() + wait
        with self._lock:
            self._seen[organization_id] = time.monotonic()
            while True:
                queue = self._queues.get(organization_id)
                if queue:
                    cmd = queue.popleft()
                    cmd.claimed_at = time.monotonic()
                    return cmd
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._lock.wait(left)
                self._seen[organization_id] = time.monotonic()

    def take_audio(self, cmd: Command) -> bytes:
        """The audio, once: the broker keeps no copy after this."""
        with self._lock:
            audio, cmd.audio = cmd.audio or b"", None
        return audio

    def finish(
        self,
        command_id: uuid.UUID,
        organization_id: uuid.UUID,
        *,
        text: str | None = None,
        error: str | None = None,
        recognize_ms: int | None = None,
        model: str | None = None,
    ) -> bool:
        with self._lock:
            cmd = self._open.get(command_id)
            if cmd is None or cmd.organization_id != organization_id:
                return False
            del self._open[command_id]
            cmd.audio = None
            cmd.text, cmd.error, cmd.recognize_ms, cmd.model = text, error, recognize_ms, model
            cmd.done.set()
        return True

    def alive(self, organization_id: uuid.UUID, within: float) -> bool:
        with self._lock:
            seen = self._seen.get(organization_id)
        return seen is not None and time.monotonic() - seen <= within

    def waiting(self) -> int:
        with self._lock:
            return sum(len(q) for q in self._queues.values())


_broker = CommandBroker()


def get_broker() -> CommandBroker:
    return _broker
