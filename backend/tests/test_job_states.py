import pytest

from smriti_backend.jobs import InvalidTransitionError, Job, JobStatus

ALLOWED = [
    (JobStatus.PENDING, JobStatus.RUNNING),
    (JobStatus.RUNNING, JobStatus.SUCCEEDED),
    (JobStatus.RUNNING, JobStatus.PENDING),
    (JobStatus.RUNNING, JobStatus.FAILED),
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
