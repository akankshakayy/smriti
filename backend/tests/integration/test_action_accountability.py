"""Plan 10.7: the daily overdue check counts only binding or accepted deadlines
(IST); accountability views per action point and per person state facts with
sources and never blame or judge. Synthetic data only."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointMention,
    ActionStatus,
    AssigneeStatus,
    DeadlineSource,
    ProposalState,
    StatusProposal,
)
from smriti_backend.actions.overdue import ensure_daily_job, mark_overdue
from smriti_backend.actions.status import local_today
from smriti_backend.audit.models import AuditLog
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.jobs import Job, PostgresJobQueue

from .conftest import MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration

BLAME = re.compile(
    r"\b(fail\w*|late|lazy|blame\w*|fault|should|must|ignor\w*|poor\w*|neglect\w*|miss(ed)?|"
    r"irresponsible|behind|slow)\b",
    re.IGNORECASE,
)


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, priya, sam = make_actor("alice"), make_actor("priya"), make_actor("sam")
    a = meeting(
        sessions, alice, "Planning", 20, [("Speaker 1", "Priya will send the deck by Friday")]
    )
    b = meeting(sessions, alice, "Review", 22, [("Speaker 1", "The deck is still being drafted")])
    today = local_today()
    with sessions.begin() as db:
        seg_a = str(
            db.scalars(
                select(TranscriptSegment.id).where(TranscriptSegment.conversation_id == a)
            ).one()
        )
        seg_b = str(
            db.scalars(
                select(TranscriptSegment.id).where(TranscriptSegment.conversation_id == b)
            ).one()
        )

        def point(title: str, **deadline: object) -> ActionPoint:
            p = ActionPoint(title=title, origin_conversation_id=a, evidence_segment_ids=[seg_a])
            db.add(p)
            db.flush()
            db.add(ActionPointAssignee(action_point_id=p.id, user_id=priya.id, display_name="Priya",
                                       confirmed=True, evidence_segment_ids=[seg_a]))  # fmt: skip
            if deadline:
                db.add(ActionPointDeadline(action_point_id=p.id, active=True, **deadline))
            return p

        stated = point("Send the deck", source=DeadlineSource.STATED, stated_as="by Friday",
                       due_date=today - timedelta(days=3), evidence_segment_ids=[seg_a],
                       acceptance=Acceptance.BINDING)  # fmt: skip
        pending = point("Call the vendor", source=DeadlineSource.SMRITI_SET, reason="default",
                        due_date=today - timedelta(days=3), evidence_segment_ids=[],
                        acceptance=Acceptance.PENDING)  # fmt: skip
        accepted = point("Book the room", source=DeadlineSource.SMRITI_SET, reason="default",
                         due_date=today - timedelta(days=1), evidence_segment_ids=[],
                         acceptance=Acceptance.ACCEPTED, accepted_by=priya.id,
                         accepted_at=datetime.now(UTC) - timedelta(days=5))  # fmt: skip
        closed = point("Old task", source=DeadlineSource.STATED, stated_as="yesterday",
                       due_date=today - timedelta(days=9), evidence_segment_ids=[seg_a],
                       acceptance=Acceptance.BINDING)  # fmt: skip
        closed.status, closed.closed_at = ActionStatus.DROPPED, datetime.now(UTC)
        db.add(ActionPointMention(action_point_id=stated.id, conversation_id=b, kind="follow_up",
                                  segment_ids=[seg_b]))  # fmt: skip
        db.add(StatusProposal(action_point_id=stated.id, conversation_id=b,
                              quote="still being drafted",
                              proposed_status=AssigneeStatus.IN_PROGRESS, segment_ids=[seg_b],
                              state=ProposalState.PENDING))  # fmt: skip
        ids = {
            "stated": stated.id,
            "pending": pending.id,
            "accepted": accepted.id,
            "closed": closed.id,
        }
    return {"alice": alice, "priya": priya, "sam": sam, "a": a, "b": b, "seg_b": seg_b, **ids}


def test_the_daily_check_marks_only_binding_or_accepted_deadlines_overdue(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as db:
        changed = mark_overdue(db)
    assert {(t.point_id, t.new.value) for t in changed} == {
        (world["stated"], "overdue"), (world["accepted"], "overdue"),
    }  # fmt: skip
    with sessions() as db:
        status = {
            k: db.get(ActionPoint, world[k]).status.value
            for k in ("stated", "pending", "accepted", "closed")
        }  # type: ignore[union-attr]
        assert status == {
            "stated": "overdue",
            "pending": "open",
            "accepted": "overdue",
            "closed": "dropped",
        }
        audit = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "action_point_status")
        ).one()
        assert audit.details["now_overdue"] == 2
    with sessions.begin() as db:
        assert mark_overdue(db) == []  # nothing new the second time


def test_the_check_is_queued_once_per_day(sessions: sessionmaker[Session]) -> None:
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    day = date(2026, 11, 23)
    with sessions.begin() as db:
        assert ensure_daily_job(db, queue, day) is True
    with sessions.begin() as db:
        assert ensure_daily_job(db, queue, day) is False
        assert ensure_daily_job(db, queue, day + timedelta(days=1)) is True
    with sessions() as db:
        assert sorted(j.payload["day"] for j in db.scalars(select(Job))) == [
            "2026-11-23",
            "2026-11-24",
        ]
    from smriti_worker.stages import HANDLERS

    assert "mark_overdue" in HANDLERS


def test_the_view_states_facts_with_sources_and_never_blames(
    client: TestClient, world: dict
) -> None:
    got = client.get(
        f"/accountability/action-points/{world['stated']}", headers=world["alice"].headers
    )
    assert got.status_code == 200
    body = got.json()
    texts = [f["text"] for f in body["facts"]]
    joined = " ".join(texts)
    assert "Status: overdue. Raised in “Planning”." in texts
    assert "Assignees: Priya (pending)." in texts
    assert any(
        t.startswith("Due ") and "(stated in the meeting as “by Friday”)" in t for t in texts
    )
    assert "The binding deadline passed 3 days ago." in texts
    assert "Discussed in 1 meeting since: “Review”." in texts
    assert "1 proposed update waiting for confirmation." in texts
    assert "No completion evidence yet." in texts
    discussed = next(f for f in body["facts"] if f["text"].startswith("Discussed"))
    assert discussed["sources"] == [
        {
            "conversation_id": str(world["b"]),
            "conversation_title": "Review",
            "segment_ids": [world["seg_b"]],
        }
    ]
    assert not BLAME.search(joined), BLAME.search(joined)
    # A Smriti deadline nobody accepted is described as not binding, and is not "overdue".
    pending = client.get(
        f"/accountability/action-points/{world['pending']}", headers=world["alice"].headers
    ).json()
    p_texts = [f["text"] for f in pending["facts"]]
    assert any("set by Smriti; not yet accepted, so not binding" in t for t in p_texts)
    assert not any("deadline passed" in t for t in p_texts)
    accepted = client.get(
        f"/accountability/action-points/{world['accepted']}", headers=world["alice"].headers
    ).json()
    assert any("accepted" in f["text"] and "by priya" in f["text"] for f in accepted["facts"])
    for view in (pending, accepted):
        assert not BLAME.search(" ".join(f["text"] for f in view["facts"]))


def test_the_person_view_shows_only_what_the_caller_may_see(
    client: TestClient, world: dict
) -> None:
    priya = world["priya"]
    mine = client.get(f"/accountability/people/{priya.id}", headers=priya.headers).json()
    assert {v["title"] for v in mine} == {
        "Send the deck",
        "Call the vendor",
        "Book the room",
        "Old task",
    }
    by_owner = client.get(
        f"/accountability/people/{priya.id}", headers=world["alice"].headers
    ).json()
    assert len(by_owner) == 4
    assert (
        client.get(f"/accountability/people/{priya.id}", headers=world["sam"].headers).json() == []
    )
    assert client.get(f"/accountability/action-points/{world['stated']}",
                      headers=world["sam"].headers).status_code == 404  # fmt: skip
