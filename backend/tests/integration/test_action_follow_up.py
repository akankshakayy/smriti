"""Plan 10.6: a later meeting proposes status changes for open action points
(exact quote, segments, snapshot), verified by a separate prompt; nothing changes
status until the assignee or an editor confirms; mentions and cross-meeting
dependencies are recorded; other users' action points are never considered.
Synthetic data only."""

import json
import re
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.follow_up import follow_up
from smriti_backend.actions.models import (
    ActionFollowUp,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDependency,
    ActionPointMention,
    StatusProposal,
)
from smriti_backend.conversations.models import SpeakerName
from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.settings import Settings
from smriti_worker.actions import run_extraction

from .conftest import MakeActor, fake_embeddings
from .test_action_extraction import ActionsLLM
from .test_search import meeting

pytestmark = pytest.mark.integration

MEETING_A = [
    ("Speaker 1", "Priya will send the budget deck by Friday"),
    ("Speaker 1", "Rahul will book the venue"),
]
MEETING_B = [
    ("Speaker 1", "Update: the budget deck has been sent to everyone"),
    ("Speaker 2", "The venue booking is stuck because the budget is not approved"),
    ("Speaker 2", "Hello everyone, thanks for joining"),
]


class FollowLLM:
    model_name = "fake-llm:test"
    endpoint = "http://fake-llm.local/v1"
    params: dict[str, Any] = {"temperature": 0.0}

    def __init__(self) -> None:
        self.calls: list[str] = []

    def complete_json(self, messages: list[Message]) -> ChatResult:
        system, user = messages[0]["content"], messages[-1]["content"]
        if system.startswith("You read a new recorded meeting"):
            self.calls.append("follow_up")
            keys = dict(re.findall(r'<action_point id="(A\d+)">Task: (.*?)\. Responsible', user))
            by_title = {title: key for key, title in keys.items()}
            refs = dict(re.findall(r"\[(S\d+)\][^\n]*?: ([^\n]*)", user))
            line = {text: ref for ref, text in refs.items()}
            deck, venue = by_title["Send the budget deck"], by_title["Book the venue"]
            reply = {
                "updates": [
                    {"action_point": deck, "status": "done", "who": "Priya",
                     "quote": "the budget deck has been sent",
                     "citations": [line[MEETING_B[0][1]]]},
                    {"action_point": venue, "status": "blocked", "who": None,
                     "quote": "stuck because the budget is not approved",
                     "citations": [line[MEETING_B[1][1]]]},
                    {"action_point": venue, "status": "done", "who": None,  # verifier rejects
                     "quote": "Hello everyone", "citations": [line[MEETING_B[2][1]]]},
                    {"action_point": deck, "status": "done", "who": None,  # not said: dropped
                     "quote": "the deck was approved", "citations": [line[MEETING_B[0][1]]]},
                ],
                "mentions": [{"action_point": deck, "citations": [line[MEETING_B[0][1]]]}],
                "dependencies": [
                    {"action_point": venue, "blocked_by": deck,
                     "quote": "because the budget is not approved",
                     "citations": [line[MEETING_B[1][1]]]},
                ],
            }  # fmt: skip
        else:
            self.calls.append("verify")
            verdicts = []
            for pid, body in re.findall(r'<proposal id="(P\d+)">(.*?)</proposal>', user, re.S):
                ok = "Hello everyone" not in body
                verdicts.append(
                    {"claim": pid, "supported": ok, "reason": "ok" if ok else "unrelated"}
                )
            reply = {"verdicts": verdicts}
        return ChatResult(
            json.dumps(reply), prompt_tokens=100, completion_tokens=20, finish_reason="stop"
        )


EXTRACT_A = {
    "action_points": [
        {"title": "Send the budget deck", "citations": ["S1"], "assignees": [{"name": "Priya"}],
         "deadline": {"stated_as": "by Friday", "citations": ["S1"]}},
        {"title": "Book the venue", "citations": ["S2"], "assignees": [{"name": "Rahul"}]},
    ]
}  # fmt: skip


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, priya, bob = make_actor("alice"), make_actor("priya"), make_actor("bob")
    a = meeting(sessions, alice, "Planning", 20, MEETING_A)
    run_extraction(
        a, sessions, LLMGateway(ActionsLLM(EXTRACT_A), PostgresSnapshotStore(sessions)), Settings()
    )
    with sessions.begin() as db:  # the "Priya" named in meeting A is this user
        db.execute(update(ActionPointAssignee).where(ActionPointAssignee.display_name == "Priya")
                   .values(user_id=priya.id))  # fmt: skip
    # Bob's own open action point, about the same topic: never Alice's business.
    other = meeting(sessions, bob, "Bob's", 19, [("Speaker 1", "Bob will send the budget deck")])
    run_extraction(other, sessions, LLMGateway(ActionsLLM(
        {"action_points": [{"title": "Send the budget deck (Bob)", "citations": ["S1"]}]}),
        PostgresSnapshotStore(sessions)), Settings())  # fmt: skip
    b = meeting(sessions, alice, "Review", 22, MEETING_B)
    with sessions.begin() as db:
        db.add(SpeakerName(conversation_id=b, speaker_label="Speaker 1", display_name="Priya"))
        points = {p.title: p.id for p in db.scalars(select(ActionPoint))}
    return {"alice": alice, "priya": priya, "bob": bob, "a": a, "b": b, **points}


def run(sessions: sessionmaker[Session], cid: uuid.UUID, llm: FollowLLM) -> int | None:
    return follow_up(cid, sessions, LLMGateway(llm, PostgresSnapshotStore(sessions)), Settings(),
                     fake_embeddings(sessions))  # fmt: skip


def test_a_later_meeting_proposes_but_changes_nothing(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = FollowLLM()
    assert run(sessions, world["b"], llm) == 2
    assert llm.calls == ["follow_up", "verify"]
    with sessions() as db:
        proposals = {
            (p.action_point_id, p.proposed_status.value): p
            for p in db.scalars(select(StatusProposal))
        }
        deck = proposals[(world["Send the budget deck"], "done")]
        venue = proposals[(world["Book the venue"], "blocked")]
        assert len(proposals) == 2 and deck.state.value == venue.state.value == "pending"
        assert (
            deck.quote == "the budget deck has been sent"
            and deck.snapshot_id
            and deck.verify_snapshot_id
        )
        assert deck.assignee_id is not None and venue.assignee_id is None
        assert deck.conversation_id == world["b"] and len(deck.segment_ids) == 1
        # Nothing changed status.
        assert {p.status.value for p in db.scalars(select(ActionPoint))} == {"open"}
        assert {a.status.value for a in db.scalars(select(ActionPointAssignee))} == {"pending"}
        mentions = {(m.action_point_id, m.kind) for m in db.scalars(select(ActionPointMention))
                    if m.conversation_id == world["b"]}  # fmt: skip
        assert mentions == {
            (world["Send the budget deck"], "follow_up"),
            (world["Book the venue"], "follow_up"),
        }
        dep = db.get(
            ActionPointDependency, (world["Book the venue"], world["Send the budget deck"])
        )
        assert dep is not None and dep.evidence_segment_ids
        record = db.scalars(select(ActionFollowUp)).one()
        considered = {c["action_point_id"] for c in record.candidates}
        assert str(world["Send the budget deck (Bob)"]) not in considered  # Bob's: never
        reasons = {r for c in record.candidates for r in c["reasons"]}
        assert {"assignee attended", "topic found in this meeting"} <= reasons
        whys = {d["why"] for d in record.dropped}
        assert {"no exact quote from real cited lines", "not supported by its cited lines"} <= whys
    again = FollowLLM()
    assert run(sessions, world["b"], again) is None and again.calls == []


def test_a_person_confirms_or_rejects_each_proposal(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    run(sessions, world["b"], FollowLLM())
    with sessions() as db:
        deck = db.scalars(
            select(StatusProposal).where(StatusProposal.proposed_status == "done")
        ).one()
        venue = db.scalars(
            select(StatusProposal).where(StatusProposal.proposed_status == "blocked")
        ).one()
    url = "/action-points/proposals/{}/decision"
    # Priya is the assignee the deck proposal is about: she confirms; it is done.
    got = client.post(
        url.format(deck.id), json={"decision": "confirm"}, headers=world["priya"].headers
    )
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["status"] == "done" and [a["status"] for a in body["assignees"]] == ["done"]
    assert [p["state"] for p in body["proposals"]] == ["confirmed"]
    assert client.post(url.format(deck.id), json={"decision": "reject"},
                       headers=world["alice"].headers).status_code == 409  # fmt: skip
    # The venue proposal is not Priya's to decide; Alice (editor) rejects it.
    assert client.post(url.format(venue.id), json={"decision": "confirm"},
                       headers=world["priya"].headers).status_code in (403, 404)  # fmt: skip
    assert client.post(url.format(venue.id), json={"decision": "confirm"},
                       headers=world["bob"].headers).status_code == 404  # fmt: skip
    rejected = client.post(
        url.format(venue.id), json={"decision": "reject"}, headers=world["alice"].headers
    )
    assert rejected.status_code == 200 and rejected.json()["status"] == "open"
    assert rejected.json()["proposals"][0]["state"] == "rejected"
