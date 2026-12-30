"""Polling loop: claims one due job at a time from the JobQueue and runs its stage.

A claimed job holds a lease (see smriti_backend.jobs.queue) that this loop
renews every heartbeat while the stage runs. By default each job runs in its
own process (`WORKER_ISOLATE_JOBS`), because that is the only way to stop one:

- a job running past its stage's hard time limit (`JOB_STAGE_MAX_SECONDS`, else
  `JOB_MAX_RUNTIME_SECONDS`) is stopped and fails without a retry;
- a job someone cancelled is stopped within `JOB_CANCEL_CHECK_SECONDS` (its status
  is already `cancelled`; nothing is recorded over it);
- a job process that dies (crash, out of memory) fails its attempt (retryable);
- if this worker dies, its job processes exit too and the lease runs out, so
  the next worker run claims the job again;
- if the lease is lost anyway (e.g. the database was unreachable for longer
  than the lease), the job process is stopped and its result is not recorded:
  the job belongs to whoever claimed it next.
"""

import logging
import multiprocessing
import os
import signal
import threading
import time
import traceback
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from multiprocessing.connection import Connection
from typing import Any

from sqlalchemy.exc import OperationalError

from smriti_backend.jobs import ClaimedJob, JobQueue, JobStatus
from smriti_backend.jobs.queue import TEST_STAGES, conversation_of
from smriti_backend.llm.usage_limit import waiting_until
from smriti_backend.settings import Settings
from smriti_backend.telemetry import Event, EventType
from smriti_backend.telemetry.direct import TelemetrySink
from smriti_worker.stages import Handler, PermanentError

logger = logging.getLogger(__name__)

# How often a job process checks that its worker is still alive.
PARENT_CHECK_SECONDS = 1.0
# Grace period for a stopped job process before it is killed.
STOP_GRACE_SECONDS = 5.0


@dataclass(frozen=True)
class RunnerConfig:
    heartbeat_seconds: float = 30.0
    max_runtime_seconds: float = 6 * 3600.0
    isolate: bool = True
    cancel_check_seconds: float = 2.0
    stage_max_seconds: tuple[tuple[str, float], ...] = ()

    @classmethod
    def from_settings(cls, settings: Settings) -> "RunnerConfig":
        return cls(
            heartbeat_seconds=settings.job_heartbeat_seconds,
            max_runtime_seconds=settings.job_max_runtime_seconds,
            isolate=settings.worker_isolate_jobs,
            cancel_check_seconds=settings.job_cancel_check_seconds,
            stage_max_seconds=tuple(sorted(settings.job_stage_max_seconds.items())),
        )

    def limit_of(self, stage: str) -> float:
        return dict(self.stage_max_seconds).get(stage, self.max_runtime_seconds)


# Stages that load audio models or whole recordings (much memory and CPU): at most one
# at a time whatever WORKER_SLOTS is, so extra slots only run the light (mostly LLM)
# stages next to them (10.25).
HEAVY_STAGES = frozenset(
    {
        "transcribe",
        "ingest_transcription",
        "diarize",
        "identify_speakers",
        "enroll_voice",
        "learn_voice",
        "measure_levels",
        "diar_eval",
        "key_eval",
        "separation_set",
        "learn_from_key",
        "voiceprint_check",
    }
)


class SlotGate:
    """Claims for several slots: a heavy stage is skipped while another slot runs one."""

    def __init__(self, heavy: Collection[str] = HEAVY_STAGES) -> None:
        self._heavy = frozenset(heavy)
        self._lock = threading.Lock()
        self._heavy_running = 0

    def claim(self, queue: JobQueue, skip_stages: Collection[str]) -> ClaimedJob | None:
        with self._lock:
            skip = frozenset(skip_stages) | (self._heavy if self._heavy_running else frozenset())
            job = queue.claim_next(skip)
            if job is not None and job.stage in self._heavy:
                self._heavy_running += 1
            return job

    def release(self, job: ClaimedJob) -> None:
        if job.stage in self._heavy:
            with self._lock:
                self._heavy_running -= 1


@dataclass(frozen=True)
class Outcome:
    # ok | permanent | error | timeout | crashed | lost
    kind: str
    detail: str = ""


# --- running a job in its own process ---------------------------------------------


def _exit_when_orphaned(parent_pid: int) -> None:
    while True:
        if os.getppid() != parent_pid:
            os._exit(70)  # the worker is gone; its lease will run out
        time.sleep(PARENT_CHECK_SECONDS)


def _child_main(
    handler: Handler, payload: dict[str, Any], conn: Connection, parent_pid: int
) -> None:
    # Ctrl+C is for the worker, which lets the current job finish.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    threading.Thread(target=_exit_when_orphaned, args=(parent_pid,), daemon=True).start()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        handler(payload)
        conn.send(("ok", ""))
    except PermanentError:
        conn.send(("permanent", traceback.format_exc()))
    except BaseException as exc:
        until = waiting_until(exc)
        if until is not None:
            conn.send(("wait", until.isoformat()))
        else:
            conn.send(("error", traceback.format_exc()))
    finally:
        conn.close()


def _stop(process: multiprocessing.process.BaseProcess) -> None:
    process.terminate()
    process.join(STOP_GRACE_SECONDS)
    if process.is_alive():
        process.kill()
        process.join()


def _cancelled(queue: JobQueue, job: ClaimedJob) -> bool:
    """A database hiccup is not a cancellation."""
    try:
        return queue.is_cancelled(job)
    except OperationalError as exc:
        logger.warning("job %s: cancellation check failed: %s", job.id, exc.orig)
        return False


def _yields(queue: JobQueue, job: ClaimedJob) -> bool:
    """A test job stops for a meeting that waits for this worker (10.78)."""
    if job.stage not in TEST_STAGES:
        return False
    try:
        return queue.should_yield(job)
    except OperationalError as exc:
        logger.warning("job %s: could not look for waiting meetings: %s", job.id, exc.orig)
        return False


def _renew(queue: JobQueue, job: ClaimedJob) -> bool:
    """Heartbeat; a database hiccup is not a lost lease (it may still expire)."""
    try:
        return queue.heartbeat(job)
    except OperationalError as exc:
        logger.warning("job %s: heartbeat failed, will retry: %s", job.id, exc.orig)
        return True


def _run_isolated(
    job: ClaimedJob, handler: Handler, queue: JobQueue, config: RunnerConfig
) -> Outcome:
    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    process = context.Process(
        target=_child_main,
        args=(handler, job.payload, send, os.getpid()),
        name=f"smriti-job-{job.stage}",
        daemon=True,
    )
    process.start()
    send.close()
    started = time.monotonic()
    limit = config.limit_of(job.stage)
    deadline = started + limit
    next_beat = started + config.heartbeat_seconds
    next_check = started + config.cancel_check_seconds
    while True:
        process.join(max(0.0, min(next_beat, next_check, deadline) - time.monotonic()))
        if not process.is_alive():
            break
        now = time.monotonic()
        if now >= deadline:
            _stop(process)
            return Outcome("timeout", f"stopped after its time limit of {limit:.0f} s")
        if now >= next_check:
            if _cancelled(queue, job):
                _stop(process)
                return Outcome("cancelled", "cancelled; stopped the job process")
            if _yields(queue, job):
                _stop(process)
                return Outcome("yielded", "stopped: a meeting needs the worker")
            next_check = now + config.cancel_check_seconds
        if now >= next_beat:
            if not _renew(queue, job):
                _stop(process)
                return Outcome("lost", "lease lost; stopped the job process")
            next_beat = now + config.heartbeat_seconds
    try:
        # A process that died closed its end: poll() is true and recv() hits EOF.
        if receive.poll():
            kind, detail = receive.recv()
            return Outcome(kind, detail)
    except EOFError:
        pass
    finally:
        receive.close()
    return Outcome("crashed", f"job process exited with code {process.exitcode} without a result")


# --- running a job in the worker itself (WORKER_ISOLATE_JOBS=false, tests) ----------


def _run_inline(
    job: ClaimedJob, handler: Handler, queue: JobQueue, config: RunnerConfig
) -> Outcome:
    """Renews the lease from a thread. A hang cannot be stopped here: past the
    maximum runtime the lease is no longer renewed, so another worker run can
    take the job over (and this one's result will not count)."""
    done = threading.Event()

    def beat() -> None:
        deadline = time.monotonic() + config.limit_of(job.stage)
        while not done.wait(config.heartbeat_seconds):
            if time.monotonic() >= deadline:
                logger.error(
                    "job %s: past the maximum runtime; no longer renewing its lease", job.id
                )
                return
            if not _renew(queue, job):
                return

    beater = threading.Thread(target=beat, name=f"heartbeat-{job.id}", daemon=True)
    beater.start()
    try:
        handler(job.payload)
        return Outcome("ok")
    except PermanentError:
        return Outcome("permanent", traceback.format_exc())
    except Exception as exc:
        until = waiting_until(exc)
        if until is not None:
            return Outcome("wait", until.isoformat())
        return Outcome("error", traceback.format_exc())
    finally:
        done.set()
        beater.join()


# --- the loop ---------------------------------------------------------------------


def _error_kind(detail: str) -> str | None:
    """The exception type from a traceback's last line ("LLMError: ..." -> "LLMError")."""
    lines = [line for line in detail.strip().splitlines() if line.strip()]
    if not lines:
        return None
    head = lines[-1].split(":", 1)[0].strip()
    return head.rsplit(".", 1)[-1][:100] if head and " " not in head else None


def _record(
    telemetry: TelemetrySink | None,
    job: ClaimedJob,
    outcome: str,
    started: float,
    detail: str = "",
) -> None:
    """One pipeline_stage_finished event; telemetry never fails a job."""
    if telemetry is None:
        return
    try:
        telemetry.emit(
            Event(
                EventType.PIPELINE_STAGE_FINISHED,
                None,  # the pipeline, not a user
                conversation_id=conversation_of(job.payload),
                resource_type="job",
                resource_id=str(job.id),
                properties={
                    "stage": job.stage,
                    "outcome": outcome,
                    "attempt": job.attempts,
                    "max_attempts": job.max_attempts,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "error": _error_kind(detail) if detail else None,
                },
            )
        )
    except Exception:
        logger.exception("job %s: telemetry failed; ignored", job.id)


def run_once(
    queue: JobQueue,
    handlers: dict[str, Handler],
    config: RunnerConfig | None = None,
    telemetry: TelemetrySink | None = None,
    skip_stages: Collection[str] = (),
    gate: SlotGate | None = None,
) -> bool:
    """Run at most one job, not of `skip_stages`. Returns False if there was nothing
    to do. With `telemetry`, each finished job is recorded as a
    pipeline_stage_finished event (outcome: succeeded, retry, failed or lost). With
    `gate` (several slots), heavy stages run one at a time."""
    config = config or RunnerConfig()
    job = gate.claim(queue, skip_stages) if gate else queue.claim_next(skip_stages)
    if job is None:
        return False
    try:
        _run_claimed(job, queue, handlers, config, telemetry)
    finally:
        if gate is not None:
            gate.release(job)
    return True


def _run_claimed(
    job: ClaimedJob,
    queue: JobQueue,
    handlers: dict[str, Handler],
    config: RunnerConfig,
    telemetry: TelemetrySink | None,
) -> None:
    started = time.monotonic()

    log = f"job {job.id} stage={job.stage} attempt={job.attempts}/{job.max_attempts}"
    handler = handlers.get(job.stage)
    if handler is None:
        logger.error("%s: no handler registered", log)
        error = f"no handler for stage {job.stage!r}"
        queue.mark_failed(job, error, retryable=False)
        _record(telemetry, job, "failed", started, error)
        return

    logger.info("%s: started", log)
    run: Callable[..., Outcome] = _run_isolated if config.isolate else _run_inline
    outcome = run(job, handler, queue, config)

    if outcome.kind == "ok":
        if queue.mark_succeeded(job):
            logger.info("%s: succeeded", log)
            _record(telemetry, job, "succeeded", started)
        else:
            logger.warning("%s: finished, but its lease was taken over; result not recorded", log)
            _record(telemetry, job, "lost", started)
    elif outcome.kind == "lost":
        logger.warning("%s: %s", log, outcome.detail)
        _record(telemetry, job, "lost", started)
    elif outcome.kind == "wait":
        # An AI usage limit: wait until it resets, without using up an attempt (10.19).
        until = datetime.fromisoformat(outcome.detail)
        if queue.mark_waiting(job, until):
            logger.warning("%s: AI usage limit reached; waiting until %s", log, outcome.detail)
            _record(telemetry, job, "waiting", started, "AIUsageLimitWait")
        else:
            logger.warning("%s: lease was taken over; wait not recorded", log)
            _record(telemetry, job, "lost", started)
    elif outcome.kind == "yielded":
        logger.info("%s: %s; it starts again later", log, outcome.detail)
        queue.mark_yielded(job)
        _record(telemetry, job, "waiting", started, "YieldedToMeeting")
    elif outcome.kind == "cancelled":
        logger.info("%s: %s", log, outcome.detail)
        _record(telemetry, job, "cancelled", started)
    elif outcome.kind == "timeout":
        logger.error("%s: %s", log, outcome.detail)
        if queue.mark_timed_out(job, config.limit_of(job.stage)) is None:
            logger.warning("%s: lease was taken over; time limit not recorded", log)
            _record(telemetry, job, "lost", started, outcome.detail)
        else:
            _record(telemetry, job, "failed", started, "StageTimeLimitError: time limit")
    elif outcome.kind == "permanent":
        logger.error("%s: permanent failure:\n%s", log, outcome.detail)
        queue.mark_failed(job, outcome.detail, retryable=False)
        _record(telemetry, job, "failed", started, outcome.detail)
    else:  # error, crashed: worth another attempt
        logger.error("%s: %s:\n%s", log, outcome.kind, outcome.detail)
        status = queue.mark_failed(job, outcome.detail or outcome.kind)
        if status is None:
            logger.warning("%s: lease was taken over; failure not recorded", log)
            _record(telemetry, job, "lost", started, outcome.detail)
        else:
            retrying = status == JobStatus.PENDING
            logger.info("%s: %s", log, "retry scheduled" if retrying else "gave up")
            _record(
                telemetry,
                job,
                "retry" if retrying else "failed",
                started,
                outcome.detail or outcome.kind,
            )


def run_forever(
    queue: JobQueue,
    handlers: dict[str, Handler],
    poll_interval: float,
    stop: threading.Event,
    config: RunnerConfig | None = None,
    telemetry: TelemetrySink | None = None,
    paused_stages: Callable[[], Collection[str]] = lambda: (),
    tick: Callable[[], None] = lambda: None,
    slots: int = 1,
) -> None:
    # Jobs left running by a worker that died are taken back by claim_next once
    # their lease runs out; nothing to do at startup.
    config = config or RunnerConfig()
    logger.info(
        "worker started; polling every %ss for stages %s (heartbeat %ss, time limit %ss, "
        "per stage %s, %s)",
        poll_interval,
        sorted(handlers),
        config.heartbeat_seconds,
        config.max_runtime_seconds,
        dict(config.stage_max_seconds) or "none",
        "one process per job" if config.isolate else "jobs run in the worker",
    )
    if slots > 1:
        logger.info("%d slots; heavy stages one at a time: %s", slots, sorted(HEAVY_STAGES))
    gate = SlotGate() if slots > 1 else None

    def loop(first: bool) -> None:
        while not stop.is_set():
            try:
                if first:
                    tick()  # e.g. queue the daily overdue check
                # E.g. the AI stages while an admin has switched AI off: left waiting.
                did_work = run_once(queue, handlers, config, telemetry, paused_stages(), gate)
            except OperationalError as exc:
                logger.error("database unavailable, retrying in %ss: %s", poll_interval, exc.orig)
                did_work = False
            if not did_work:
                stop.wait(poll_interval)

    # More slots (WORKER_SLOTS, 10.25): e.g. the summary and the action points of a
    # meeting at the same time; heavy stages still one at a time (SlotGate).
    others = [
        threading.Thread(target=loop, args=(False,), name=f"slot-{n}", daemon=True)
        for n in range(1, slots)
    ]
    for thread in others:
        thread.start()
    loop(True)
    for thread in others:
        thread.join()
    logger.info("worker stopped")
