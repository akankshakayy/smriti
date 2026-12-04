"""Plan 10.3: action point extraction with citations and a separate verification
(mocked LLM), on the redacted transcript; relative deadlines resolved in IST and
kept as said; dependencies; everything dropped is logged. Synthetic data only."""

import json
import re
import uuid
from datetime import date
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.extraction import extract_actions
from smriti_backend.actions.models import (
    ActionExtraction,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
    ActionPointMention,
)
from smriti_backend.audit.models import AuditLog
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.settings import Settings

from .conftest import MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration

LINES = [
    ("Speaker 1", "Priya will send the budget deck by Friday, call her on 9876543210"),
    ("Speaker 2", "I will book the venue once the budget is approved"),
    ("Speaker 1", "Hello everyone, thanks for joining"),
]


class ActionsLLM:
    """A fake LLM for actions.extract / actions.verify (by their system prompts)."""

    model_name = "fake-llm:test"
    endpoint = "http://fake-llm.local/v1"
    params: dict[str, Any] = {"temperature": 0.0}

    def __init__(self, extract: object, reject_titles: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        self.extract = extract
        self.reject = reject_titles
        self.calls: list[tuple[str, list[Message]]] = []

    def complete_json(self, messages: list[Message]) -> ChatResult:
        kind = "extract" if messages[0]["content"].startswith("You find the action") else "verify"
        self.calls.append((kind, messages))
        if kind == "extract":
            reply = self.extract
        else:
            user = messages[-1]["content"]
            verdicts = []
            for cid, body in re.findall(
                r'<action_point id="(A\d+)">(.*?)</action_point>', user, re.S
            ):
                title = re.search(r"Task: (.*?)\. Responsible", body).group(1)  # type: ignore[union-attr]
                ok = title not in self.reject
                verdicts.append(
                    {"claim": cid, "supported": ok, "reason": "said" if ok else "not said"}
                )
            reply = {"verdicts": verdicts}
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return ChatResult(text, prompt_tokens=100, completion_tokens=20, finish_reason="stop")


EXTRACT = {
    "action_points": [
        {
            "title": "Send the budget deck",
            "citations": ["S1"],
            "assignees": [{"name": "Priya", "speaker": None, "citations": ["S1"]}],
            "deadline": {"stated_as": "by Friday", "citations": ["S1"]},
        },
        {
            "title": "Book the venue",
            "description": "After the budget is approved",
            "citations": ["S2"],
            "assignees": [{"name": None, "speaker": "Speaker 2", "citations": ["S2"]}],
            "deadline": None,
            "blocked_by": [{"index": 0, "citations": ["S2"]}],
        },
        {"title": "Invented task", "citations": [], "assignees": []},
        {"title": "Hire a designer", "citations": ["S3"], "assignees": [{"name": "Rahul"}]},
        {
            "title": "Share the notes",
            "citations": ["S3"],
            "assignees": [{"name": "Rahul", "citations": ["S3"]}],
            "deadline": {"stated_as": "by Monday", "citations": ["S3"]},
        },
    ]
}


@pytest.fixture
def world(make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice = make_actor("alice")
    cid = meeting(sessions, alice, "Launch", 20, LINES)  # 2026-10-20 10:00 UTC, a Tuesday
    return {"alice": alice, "cid": cid}


def run(sessions: sessionmaker[Session], cid: uuid.UUID, llm: ActionsLLM) -> int | None:
    gateway = LLMGateway(llm, PostgresSnapshotStore(sessions))
    return extract_actions(cid, sessions, gateway, Settings())


def test_extracts_cited_verified_action_points(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = ActionsLLM(EXTRACT, reject_titles={"Hire a designer"})
    assert run(sessions, world["cid"], llm) == 3
    with sessions() as db:
        segs = {s.text: str(s.id) for s in db.scalars(select(TranscriptSegment))}
        points = {p.title: p for p in db.scalars(select(ActionPoint))}
        assert set(points) == {"Send the budget deck", "Book the venue", "Share the notes"}
        deck, venue, notes = (
            points[t] for t in ("Send the budget deck", "Book the venue", "Share the notes")
        )
        assert deck.evidence_segment_ids == [segs[LINES[0][1]]] and deck.snapshot_id is not None
        assert venue.description == "After the budget is approved"

        def assignees(p: ActionPoint) -> list[tuple[str, bool, str | None, str]]:
            return [
                (a.display_name, a.confirmed, a.speaker_label, a.status.value)
                for a in db.scalars(
                    select(ActionPointAssignee).where(ActionPointAssignee.action_point_id == p.id)
                )
            ]

        assert assignees(deck) == [("Priya", True, None, "pending")]
        assert assignees(venue) == [("unconfirmed (Speaker 2)", False, "Speaker 2", "pending")]
        assert assignees(notes) == []  # "Rahul" is not said in the cited line
        [deadline] = db.scalars(select(ActionPointDeadline)).all()
        assert deadline.action_point_id == deck.id
        assert (deadline.source.value, deadline.acceptance.value) == ("stated", "binding")
        assert deadline.stated_as == "by Friday" and deadline.due_date == date(2026, 10, 23)
        assert "budget deck by Friday" in (deadline.quote or "")
        assert deadline.evidence_segment_ids == [segs[LINES[0][1]]]
        [dep] = db.scalars(select(ActionPointDependency)).all()
        assert (dep.action_point_id, dep.blocked_by_id) == (venue.id, deck.id)
        assert len(db.scalars(select(ActionPointMention)).all()) == 3
        record = db.scalars(select(ActionExtraction)).one()
        reasons = {(d["what"], d["why"]) for d in record.dropped}
        assert ("action point", "no title or no citation to a real line") in reasons
        assert ("action point", "not supported by its cited lines") in reasons
        assert ("assignee", "not named in, and not a speaker of, the cited lines") in reasons
        assert ("deadline", "not said in the cited lines") in reasons
        assert [c["step"] for c in record.calls] == ["extract", "verify"]
        assert record.prompt_version == "actions.extract@4;actions.verify@2"
        audit = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "action_extraction")
        ).one()
        assert audit.details["created"] == 3 and audit.details["proposed"] == 4
        snaps = {s.purpose for s in db.scalars(select(LLMSnapshot))}
        assert {"actions.extract", "actions.verify"} <= snaps
    # The prompt saw the redacted, escaped transcript, under the security rule.
    system, user = llm.calls[0][1][0]["content"], llm.calls[0][1][1]["content"]
    assert "Security rule" in system and "2026-10-20 (Tuesday)" in system
    assert "[PHONE]" in user and "9876543210" not in user
    verify_user = llm.calls[1][1][1]["content"]
    assert "Hello everyone" in verify_user and "Invented task" not in verify_user


def test_a_second_run_on_the_same_version_does_nothing(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    assert run(sessions, world["cid"], ActionsLLM(EXTRACT)) == 4
    again = ActionsLLM(EXTRACT)
    assert run(sessions, world["cid"], again) is None and again.calls == []


def test_a_reply_with_the_wrong_shape_is_an_error_worth_retrying(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    from smriti_backend.actions.extraction import ActionsOutputError

    with pytest.raises(ActionsOutputError):
        run(sessions, world["cid"], ActionsLLM({"action_points": "send the deck"}))
    with sessions() as db:
        assert db.scalars(select(ActionPoint)).all() == []
        assert db.scalars(select(ActionExtraction)).all() == []


def test_summarize_queues_only_the_evaluator(
    world: dict, sessions: sessionmaker[Session], tmp_path: object
) -> None:
    from smriti_backend.jobs import Job, PostgresJobQueue
    from smriti_backend.llm.testing import ScriptedChatClient
    from smriti_backend.storage import LocalFileStorage
    from smriti_worker.summarize import summarize_conversation

    reply = {"summary": [{"text": "Budget deck", "citations": ["S1"]}], "decisions": [],
             "commitments": [], "action_items": []}  # fmt: skip
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    summarize_conversation(
        world["cid"], sessions, LocalFileStorage(tmp_path),  # type: ignore[arg-type]
        LLMGateway(ScriptedChatClient([json.dumps(reply)]), PostgresSnapshotStore(sessions)),
        12_000, "English", None, queue,
    )  # fmt: skip
    with sessions() as db:
        # Extraction was queued by `screen`, next to the summary (10.25).
        assert [j.stage for j in db.scalars(select(Job))] == ["evaluate_summary"]


def test_an_empty_reply_means_no_action_points(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    """The 7B model answers {} when there is nothing to extract (seen on a 20 s
    recording): that is "none", not an error to retry."""
    llm = ActionsLLM("{}")
    assert run(sessions, world["cid"], llm) == 0
    assert [kind for kind, _ in llm.calls] == ["extract"]  # nothing to verify
    with sessions() as db:
        assert db.scalars(select(ActionExtraction)).one().created_count == 0


def test_the_v2_prompt_has_placeholders_not_a_copyable_example() -> None:
    from smriti_backend.actions.extraction import EXTRACT_PROMPT
    from smriti_backend.llm import get_prompt

    assert EXTRACT_PROMPT == ("actions.extract", 4)
    system = get_prompt(*EXTRACT_PROMPT).messages[0][1].template
    for placeholder in ("<TASK>", "<PERSON>", "<DEADLINE PHRASE>", "<S-REF>"):
        assert placeholder in system
    for realistic in ("Priya", "budget", "Friday", "deck"):
        assert realistic not in system, realistic
