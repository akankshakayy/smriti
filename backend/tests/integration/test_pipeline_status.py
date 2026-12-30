"""GET /conversations/{id}/status and POST .../stages/{stage}/retry: each stage's
state from its newest job, behind conversation access control, and retrying
only what has failed, once."""

import threading
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import ClaimedJob, Job, JobStatus, PostgresJobQueue, get_job_queue
from smriti_backend.pipeline.status import error_summary

from .conftest import Actor, MakeActor

pytestmark = pytest.mark.integration

TRACEBACK = """Traceback (most recent call last):
  File "worker/stages.py", line 80, in summarize
    summarize_conversation(...)
smriti_backend.llm.client.LLMError: LLM endpoint http://127.0.0.1:11434/v1 unreachable
"""


@pytest.fixture
def queue(client: TestClient, sessions: sessionmaker[Session]) -> PostgresJobQueue:
    q = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    client.app.dependency_overrides[get_job_queue] = lambda: q  # type: ignore[attr-defined]
    return q


def create(
    client: TestClient, actor: Actor, *, completed: bool, sessions: sessionmaker[Session]
) -> uuid.UUID:
    response = client.post(
        "/conversations",
        json={"title": "Standup", "meeting_type": "in_room"},
        headers=actor.headers,
    )
    assert response.status_code == 201, response.text
    cid = uuid.UUID(response.json()["id"])
    if completed:
        with sessions.begin() as session:
            session.execute(
                update(Conversation)
                .where(Conversation.id == cid)
                .values(recording_completed_at=datetime.now(UTC))
            )
    return cid


def run(queue: PostgresJobQueue, stage: str, cid: uuid.UUID, outcome: str) -> uuid.UUID:
    """Enqueue a stage's job and take it to `outcome` the way the worker would."""
    job_id = queue.enqueue(stage, {"conversation_id": str(cid)})
    if outcome == "pending":
        return job_id
    claimed = queue.claim_next()
    assert claimed is not None and claimed.id == job_id
    CLAIMS[job_id] = claimed
    if outcome == "succeeded":
        queue.mark_succeeded(claimed)
    elif outcome == "failed":
        queue.mark_failed(claimed, TRACEBACK, retryable=False)
    elif outcome == "retrying":
        queue.mark_failed(claimed, TRACEBACK)
    return job_id


# The claims of jobs left running, to finish them later in a test.
CLAIMS: dict[uuid.UUID, ClaimedJob] = {}


def status_of(client: TestClient, actor: Actor, cid: uuid.UUID) -> dict:
    response = client.get(f"/conversations/{cid}/status", headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


def by_stage(body: dict) -> dict[str, dict]:
    return {s["stage"]: s for s in body["stages"]}


def test_states_attempts_and_errors(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice = make_actor("alice")
    cid = create(client, alice, completed=False, sessions=sessions)
    assert status_of(client, alice, cid)["state"] == "awaiting_audio"

    with sessions.begin() as session:
        session.execute(update(Conversation).values(recording_completed_at=datetime.now(UTC)))
    assert status_of(client, alice, cid)["state"] == "idle"  # complete, nothing queued

    run(queue, "transcribe", cid, "succeeded")
    run(queue, "diarize", cid, "running")
    body = status_of(client, alice, cid)
    assert body["state"] == "running"
    stages = by_stage(body)
    assert [s["stage"] for s in body["stages"]] == [
        "transcribe",
        "diarize",
        "screen",
        "summarize",
        "evaluate_summary",
        "extract_actions",
        "follow_up",
        "index",
    ]
    assert (stages["transcribe"]["state"], stages["transcribe"]["attempts"]) == ("succeeded", 1)
    assert stages["diarize"]["state"] == "running"
    assert stages["summarize"] == {
        "stage": "summarize",
        "state": "not_started",
        "job_id": None,
        "job_stage": None,
        "attempts": 0,
        "max_attempts": None,
        "error": None,
        "reason": None,
        "next_attempt_at": None,
        "started_at": None,
        "finished_at": None,
        "waiting_for": None,
        "waiting_until": None,
        "waiting_since": None,
    }

    queue.mark_succeeded(CLAIMS[uuid.UUID(by_stage(body)["diarize"]["job_id"])])
    run(queue, "summarize", cid, "retrying")
    summarize = by_stage(status_of(client, alice, cid))["summarize"]
    # Waiting for its second attempt: still running, the error says why.
    assert summarize["state"] == "pending"
    assert (summarize["attempts"], summarize["max_attempts"]) == (1, 3)
    assert summarize["error"] == error_summary(TRACEBACK)
    assert summarize["next_attempt_at"] is not None

    claimed = queue.claim_next()
    assert claimed is not None
    queue.mark_failed(claimed, TRACEBACK, retryable=False)
    body = status_of(client, alice, cid)
    assert body["state"] == "failed"
    summarize = by_stage(body)["summarize"]
    assert summarize["state"] == "failed"
    assert summarize["error"] == (
        "smriti_backend.llm.client.LLMError: LLM endpoint http://127.0.0.1:11434/v1 unreachable"
    )
    assert "Traceback" not in summarize["error"]  # the last line only, not the stack


def test_all_succeeded(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice = make_actor("alice")
    cid = create(client, alice, completed=True, sessions=sessions)
    for stage in (
        "transcribe",
        "diarize",
        "screen",
        "summarize",
        "evaluate_summary",
        "extract_actions",
        "follow_up",
        "index",
    ):
        run(queue, stage, cid, "succeeded")

    assert status_of(client, alice, cid)["state"] == "succeeded"


def test_status_needs_access_and_is_audited(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice, mallory = make_actor("alice"), make_actor("mallory")
    admin = make_actor("root", Role.ADMIN)
    cid = create(client, alice, completed=True, sessions=sessions)
    run(queue, "transcribe", cid, "failed")

    assert client.get(f"/conversations/{cid}/status", headers=mallory.headers).status_code == 404
    # Admins have no access to meetings by default either.
    assert client.get(f"/conversations/{cid}/status", headers=admin.headers).status_code == 404
    assert status_of(client, alice, cid)["state"] == "failed"
    with sessions() as session:
        reads = session.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "pipeline_status", AuditLog.resource_id == str(cid)
            )
        ).all()
    assert [r.actor_user_id for r in reads] == [alice.id]


def test_retry_queues_the_failed_stage_once(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice = make_actor("alice")
    cid = create(client, alice, completed=True, sessions=sessions)
    run(queue, "transcribe", cid, "succeeded")
    failed = run(queue, "diarize", cid, "failed")

    response = client.post(f"/conversations/{cid}/stages/diarize/retry", headers=alice.headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "running"
    diarize = by_stage(body)["diarize"]
    assert (diarize["state"], diarize["attempts"]) == ("pending", 0)
    assert diarize["job_id"] != str(failed)
    with sessions() as session:
        jobs = session.scalars(
            select(Job).where(Job.stage == "diarize").order_by(Job.created_at)
        ).all()
        [entry] = session.scalars(select(AuditLog).where(AuditLog.resource_type == "job")).all()
    # The failed job stays as it was (terminal); the retry is a new job.
    assert [(j.status, j.payload) for j in jobs] == [
        (JobStatus.FAILED, {"conversation_id": str(cid)}),
        (JobStatus.PENDING, {"conversation_id": str(cid)}),
    ]
    assert entry.details == {
        "conversation_id": str(cid),
        "stage": "diarize",
        "retry_of": str(failed),
        "was": "failed",
        "providers": None,
    }

    # A second click finds nothing failed any more.
    again = client.post(f"/conversations/{cid}/stages/diarize/retry", headers=alice.headers)
    assert again.status_code == 409


def test_concurrent_retries_queue_one_job(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice = make_actor("alice")
    cid = create(client, alice, completed=True, sessions=sessions)
    run(queue, "transcribe", cid, "failed")
    codes: list[int] = []

    def click() -> None:
        codes.append(
            client.post(
                f"/conversations/{cid}/stages/transcribe/retry", headers=alice.headers
            ).status_code
        )

    threads = [threading.Thread(target=click) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(codes) == [200, 409, 409, 409]
    with sessions() as session:
        pending = session.scalars(
            select(Job).where(Job.stage == "transcribe", Job.status == JobStatus.PENDING)
        ).all()
    assert len(pending) == 1


@pytest.mark.parametrize(
    ("setup", "stage", "code"),
    [
        ("succeeded", "transcribe", 409),
        ("running", "transcribe", 409),
        (None, "transcribe", 409),
        ("failed", "translate", 404),
    ],
)
def test_retry_only_failed_known_stages(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
    setup: str | None,
    stage: str,
    code: int,
) -> None:
    alice = make_actor("alice")
    cid = create(client, alice, completed=True, sessions=sessions)
    if setup:
        run(queue, "transcribe", cid, setup)

    response = client.post(f"/conversations/{cid}/stages/{stage}/retry", headers=alice.headers)

    assert response.status_code == code


def test_retry_needs_edit_access(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice, bob, mallory = make_actor("alice"), make_actor("bob"), make_actor("mallory")
    cid = create(client, alice, completed=True, sessions=sessions)
    run(queue, "transcribe", cid, "failed")
    shared = client.post(
        f"/conversations/{cid}/shares",
        json={"user_id": str(bob.id), "level": "viewer"},
        headers=alice.headers,
    )
    assert shared.status_code == 200, shared.text

    # A viewer sees the failure but may not retry; a stranger learns nothing.
    assert status_of(client, bob, cid)["state"] == "failed"
    assert (
        client.post(
            f"/conversations/{cid}/stages/transcribe/retry", headers=bob.headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/conversations/{cid}/stages/transcribe/retry", headers=mallory.headers
        ).status_code
        == 404
    )
    with sessions() as session:
        assert len(session.scalars(select(Job).where(Job.stage == "transcribe")).all()) == 1


def test_error_summary() -> None:
    assert error_summary(None) is None
    assert error_summary("  plain message \n") == "plain message"
    assert error_summary("x" * 600).endswith("…")
    assert len(error_summary("x" * 600) or "") == 500


def test_conversations_carry_their_pipeline_state(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    alice = make_actor("alice")
    waiting = create(client, alice, completed=False, sessions=sessions)
    broken = create(client, alice, completed=True, sessions=sessions)
    done = create(client, alice, completed=True, sessions=sessions)
    run(queue, "transcribe", broken, "failed")
    for stage in (
        "transcribe",
        "diarize",
        "screen",
        "summarize",
        "evaluate_summary",
        "extract_actions",
        "follow_up",
        "index",
    ):
        run(queue, stage, done, "succeeded")
    # An older failure doesn't count once a retry of that stage succeeded.
    retried = create(client, alice, completed=True, sessions=sessions)
    run(queue, "transcribe", retried, "failed")
    run(queue, "transcribe", retried, "running")

    listed = client.get("/conversations", headers=alice.headers).json()

    states = {uuid.UUID(c["id"]): c["pipeline_state"] for c in listed}
    assert states == {
        waiting: "awaiting_audio",
        broken: "failed",
        done: "succeeded",
        retried: "running",
    }
    one = client.get(f"/conversations/{broken}", headers=alice.headers).json()
    assert one["pipeline_state"] == "failed"


def test_conversations_say_when_they_were_last_processed(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    queue: PostgresJobQueue,
) -> None:
    # Plan 14.5: the freshness badge ("processed 5 min ago").
    alice = make_actor("alice")
    fresh = create(client, alice, completed=True, sessions=sessions)
    broken = create(client, alice, completed=True, sessions=sessions)
    run(queue, "transcribe", fresh, "succeeded")
    last = run(queue, "diarize", fresh, "succeeded")
    run(queue, "transcribe", broken, "failed")

    listed = {
        uuid.UUID(c["id"]): c["processed_at"]
        for c in client.get("/conversations", headers=alice.headers).json()
    }
    with sessions() as db:
        finished = db.get(Job, last).finished_at
    assert listed[broken] is None  # nothing finished successfully
    assert datetime.fromisoformat(listed[fresh]) == finished
    one = client.get(f"/conversations/{fresh}", headers=alice.headers).json()
    assert datetime.fromisoformat(one["processed_at"]) == finished
