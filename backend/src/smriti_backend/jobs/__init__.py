from smriti_backend.db import get_sessionmaker
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.queue import ClaimedJob, JobQueue, PostgresJobQueue
from smriti_backend.jobs.states import InvalidTransitionError, JobStatus
from smriti_backend.settings import get_settings

__all__ = [
    "ClaimedJob",
    "InvalidTransitionError",
    "Job",
    "JobQueue",
    "JobStatus",
    "PostgresJobQueue",
    "get_job_queue",
]


def get_job_queue() -> JobQueue:
    settings = get_settings()
    return PostgresJobQueue(
        get_sessionmaker(),
        default_max_attempts=settings.job_max_attempts,
        retry_backoff_seconds=settings.job_retry_backoff_seconds,
        lease_seconds=settings.job_lease_seconds,
    )
