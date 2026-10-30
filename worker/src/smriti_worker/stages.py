"""Pipeline stage handlers, keyed by the job's `stage` name.

A handler receives the job payload. Raising any exception schedules a retry;
raise PermanentError when retrying cannot help (e.g. invalid input).
"""

import logging
import uuid
from collections.abc import Callable
from typing import Any

from smriti_backend.db import get_sessionmaker
from smriti_backend.jobs import get_job_queue
from smriti_backend.storage import get_storage
from smriti_worker.asr import UnreadableAudioError, get_transcriber
from smriti_worker.diarization import DiarizationModelMissingError, get_diarizer
from smriti_worker.diarize import DiarizationInputError, diarize_conversation
from smriti_worker.transcribe import TranscriptionInputError, transcribe_conversation

logger = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], None]


class PermanentError(Exception):
    """Fail the job immediately, without retries."""


def ping(payload: dict[str, Any]) -> None:
    """Test stage: proves the worker picks up and completes jobs."""
    logger.info("ping: %s", payload)


def _conversation_id(payload: dict[str, Any]) -> uuid.UUID:
    try:
        return uuid.UUID(payload["conversation_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PermanentError(f"invalid payload {payload!r}: needs conversation_id") from exc


def transcribe(payload: dict[str, Any]) -> None:
    """Speech recognition for every track of a completed recording."""
    try:
        transcribe_conversation(
            _conversation_id(payload),
            get_sessionmaker(),
            get_storage(),
            get_transcriber(),
            get_job_queue(),
        )
    except (TranscriptionInputError, UnreadableAudioError) as exc:
        raise PermanentError(str(exc)) from exc


def diarize(payload: dict[str, Any]) -> None:
    """Anonymous speaker labels on top of the raw transcript."""
    try:
        diarize_conversation(
            _conversation_id(payload), get_sessionmaker(), get_storage(), get_diarizer()
        )
    except (DiarizationInputError, DiarizationModelMissingError, UnreadableAudioError) as exc:
        # A missing model is a setup problem: fail now with the fix in the error,
        # then `python -m smriti_worker backfill-diarize` once it is installed.
        raise PermanentError(str(exc)) from exc


HANDLERS: dict[str, Handler] = {
    "ping": ping,
    "transcribe": transcribe,
    "diarize": diarize,
}
