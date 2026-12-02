import pytest

from smriti_backend.jobs import InvalidTransitionError, Job, JobStatus

ALLOWED = [
    (JobStatus.PENDING, JobStatus.RUNNING),
    (JobStatus.RUNNING, JobStatus.SUCCEEDED),
    (JobStatus.RUNNING, JobStatus.PENDING),
    (JobStatus.RUNNING, JobStatus.FAILED),
    (JobStatus.PENDING, JobStatus.CANCELLED),
    (JobStatus.RUNNING, JobStatus.CANCELLED),
]


@pytest.mark.parametrize(("current", "target"), ALLOWED)
def test_allowed_transitions(current: JobStatus, target: JobStatus) -> None:
    job = Job(stage="x", payload={}, max_attempts=1, status=current)

    job.transition(target)

    assert job.status == target


@pytest.mark.parametrize(
    ("current", "target"),
    [(c, t) for c in JobStatus for t in JobStatus if (c, t) not in ALLOWED],
)
def test_disallowed_transitions(current: JobStatus, target: JobStatus) -> None:
    job = Job(stage="x", payload={}, max_attempts=1, status=current)

    with pytest.raises(InvalidTransitionError):
        job.transition(target)

    assert job.status == current


def test_long_job_errors_keep_the_exception_line() -> None:
    from smriti_backend.jobs.queue import MAX_ERROR_LENGTH, clip_error

    trace = "Traceback (most recent call last):\n" + "  File x, line 1\n" * 1000
    error = trace + "sqlalchemy.exc.NoReferencedTableError: table 'users' not found"
    clipped = clip_error(error)
    assert len(clipped) <= MAX_ERROR_LENGTH
    assert clipped.startswith("Traceback") and clipped.endswith("table 'users' not found")
    assert "[... traceback shortened ...]" in clipped
    assert clip_error("short") == "short"
