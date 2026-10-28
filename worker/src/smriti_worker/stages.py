"""Pipeline stage handlers, keyed by the job's `stage` name.

A handler receives the job payload. Raising any exception schedules a retry;
raise PermanentError when retrying cannot help (e.g. invalid input).
"""

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], None]


class PermanentError(Exception):
    """Fail the job immediately, without retries."""


def ping(payload: dict[str, Any]) -> None:
    """Test stage: proves the worker picks up and completes jobs."""
    logger.info("ping: %s", payload)


HANDLERS: dict[str, Handler] = {
    "ping": ping,
}
