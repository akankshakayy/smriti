"""Polling loop: claims one due job at a time from the JobQueue and runs its stage."""

import logging
import threading
import traceback

from sqlalchemy.exc import OperationalError

from smriti_backend.jobs import JobQueue, JobStatus
from smriti_worker.stages import Handler, PermanentError

logger = logging.getLogger(__name__)


def run_once(queue: JobQueue, handlers: dict[str, Handler]) -> bool:
    """Run at most one job. Returns False if there was nothing to do."""
    job = queue.claim_next()
    if job is None:
        return False

    log = f"job {job.id} stage={job.stage} attempt={job.attempts}/{job.max_attempts}"
    handler = handlers.get(job.stage)
    if handler is None:
        logger.error("%s: no handler registered", log)
        queue.mark_failed(job.id, f"no handler for stage {job.stage!r}", retryable=False)
        return True

    logger.info("%s: started", log)
    try:
        handler(job.payload)
    except PermanentError as exc:
        logger.error("%s: permanent failure: %s", log, exc)
        queue.mark_failed(job.id, traceback.format_exc(), retryable=False)
    except Exception:
        logger.exception("%s: failed", log)
        status = queue.mark_failed(job.id, traceback.format_exc())
        logger.info("%s: %s", log, "retry scheduled" if status == JobStatus.PENDING else "gave up")
    else:
        queue.mark_succeeded(job.id)
        logger.info("%s: succeeded", log)
    return True


def run_forever(
    queue: JobQueue,
    handlers: dict[str, Handler],
    poll_interval: float,
    stop: threading.Event,
) -> None:
    # v1 runs a single worker, so anything still "running" was interrupted.
    requeued = queue.requeue_running()
    if requeued:
        logger.warning("requeued %d job(s) left running by a previous worker", requeued)

    logger.info("worker started; polling every %ss for stages: %s", poll_interval, sorted(handlers))
    while not stop.is_set():
        try:
            did_work = run_once(queue, handlers)
        except OperationalError as exc:
            logger.error("database unavailable, retrying in %ss: %s", poll_interval, exc.orig)
            did_work = False
        if not did_work:
            stop.wait(poll_interval)
    logger.info("worker stopped")
