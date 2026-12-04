"""Plan 9.2: a separate evaluator checks each summary item against only its cited
lines: unsupported items are hidden (and logged), partial ones flagged; verdicts,
the evaluator's snapshot and the pass rate are stored. Synthetic data only."""

import json
import re
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.agent import builtin_tools
from smriti_backend.agent.tools import ToolContext
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import TranscriptKind
from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.testing import ScriptedChatClient
from smriti_backend.summaries.evaluator import evaluate_summary
from smriti_backend.summaries.models import Summary, SummaryItem

from .conftest import MakeActor
from .test_summaries_api import add_summary, add_version, create

pytestmark = pytest.mark.integration


class JudgeLLM(ScriptedChatClient):
    """Supported for "Launch planning", partial for the decision, unsupported for the
    commitment; and remembers what it was shown."""

    def complete_json(self, messages: list[Message]) -> ChatResult:
        self.calls.append(messages)
        user = messages[-1]["content"]
        verdicts = []
        for key, body in re.findall(r'<item id="(I\d+)"[^>]*>(.*?)</item>', user, re.S):
            if "Launch planning" in body:
                verdicts.append({"item": key, "verdict": "supported", "reason": "said"})
            elif "Launch in March" in body:
                verdicts.append({"item": key, "verdict": "partial", "reason": "only proposed"})
            # the commitment gets no verdict: counted as unsupported

        from smriti_backend.llm.client import ChatResult

        return ChatResult(json.dumps({"verdicts": verdicts}), 100, 20, "stop")


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice = make_actor("alice")
    cid = create(client, alice)
    raw_id, segs = add_version(sessions, cid, TranscriptKind.RAW_ASR)
    summary_id = add_summary(sessions, cid, raw_id, segs)
    return {"alice": alice, "cid": cid, "summary": summary_id, "segs": segs}


def run(sessions: sessionmaker[Session], cid: str, llm: ScriptedChatClient) -> float | None:
    return evaluate_summary(
        uuid.UUID(cid), sessions, LLMGateway(llm, PostgresSnapshotStore(sessions))
    )


def test_verdicts_snapshot_and_pass_rate_are_stored(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = JudgeLLM()
    assert run(sessions, world["cid"], llm) == pytest.approx(0.3333, abs=1e-3)
    with sessions() as db:
        items = {i.text: i for i in db.scalars(select(SummaryItem))}
        assert {t: i.verdict for t, i in items.items()} == {
            "Launch planning": "supported",
            "Launch in March": "partial",
            "Send the deck": "unsupported",
        }
        assert items["Send the deck"].verdict_reason == "the evaluator gave no verdict"
        assert all(i.evaluator_snapshot_id for i in items.values())
        summary = db.get(Summary, world["summary"])
        assert summary.evaluated_at and summary.evaluator_prompt == "summary.evaluate@2"  # type: ignore[union-attr]
        audit = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "summary_evaluation")
        ).one()
        assert audit.details["unsupported"] == 1 and len(audit.details["hidden"]) == 1
    # The evaluator saw each item with only its own cited lines, under the security rule.
    system, user = llm.calls[0][0]["content"], llm.calls[0][1]["content"]
    assert "Security rule" in system and "You did not write the summary" in system
    commitment = re.search(r'<item id="I3"[^>]*>(.*?)</item>', user, re.S).group(1)  # type: ignore[union-attr]
    assert (
        "Owner: Priya. Due: Friday." in commitment and "Priya sends the deck Friday." in commitment
    )
    assert "Launch in March." not in commitment
    # Already evaluated: nothing more.
    again = JudgeLLM()
    assert run(sessions, world["cid"], again) is None and again.calls == []


def test_employees_never_see_unsupported_items(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    before = client.get(
        f"/conversations/{world['cid']}/summary", headers=world["alice"].headers
    ).json()
    assert before["evaluated_at"] is None and len(before["items"]) == 3
    run(sessions, world["cid"], JudgeLLM())
    body = client.get(
        f"/conversations/{world['cid']}/summary", headers=world["alice"].headers
    ).json()
    assert [(i["text"], i["verdict"]) for i in body["items"]] == [
        ("Launch planning", "supported"),
        ("Launch in March", "partial"),
    ]
    assert body["hidden_count"] == 1 and body["pass_rate"] == pytest.approx(0.3333, abs=1e-3)
    assert body["items"][1]["verdict_reason"] == "only proposed"
    # Nor do agents.
    with sessions() as db:
        alice = db.get(User, world["alice"].id)
        tool = builtin_tools.get_summary(
            ToolContext(db, alice), builtin_tools.ConversationArgs(conversation_id=world["cid"])
        )  # type: ignore[arg-type]
    assert [i["text"] for i in tool["items"]] == ["Launch planning", "Launch in March"]


def test_a_reply_that_is_not_json_is_retried(world: dict, sessions: sessionmaker[Session]) -> None:
    from smriti_backend.summaries.evaluator import EvaluationOutputError

    with pytest.raises(EvaluationOutputError):
        run(sessions, world["cid"], ScriptedChatClient(["all good"]))
    with sessions() as db:
        assert db.get(Summary, world["summary"]).evaluated_at is None  # type: ignore[union-attr]


class FirstEmptyLLM(JudgeLLM):
    """Replies with no verdicts at all `empty` times, then judges like JudgeLLM."""

    def __init__(self, empty: int) -> None:
        super().__init__()
        self.empty = empty

    def complete_json(self, messages: list[Message]) -> ChatResult:
        if len(self.calls) < self.empty:
            self.calls.append(messages)
            return ChatResult(json.dumps({"verdicts": []}), 100, 20, "stop")
        return super().complete_json(messages)


def test_a_reply_with_no_verdicts_is_asked_again_once(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    """Plan 10.34: an empty reply is a failed reply, not a judgement; the items are
    not hidden because of it unless the second reply is empty too."""
    llm = FirstEmptyLLM(empty=1)
    assert run(sessions, world["cid"], llm) == pytest.approx(0.3333, abs=1e-3)
    assert len(llm.calls) == 2
    with sessions() as db:
        assert {i.text: i.verdict for i in db.scalars(select(SummaryItem))}["Launch planning"] == (
            "supported"
        )


def test_two_empty_replies_leave_every_item_unsupported(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    llm = FirstEmptyLLM(empty=2)
    assert run(sessions, world["cid"], llm) == 0.0
    assert len(llm.calls) == 2  # asked again once, not more
    with sessions() as db:
        assert {i.verdict for i in db.scalars(select(SummaryItem))} == {"unsupported"}


def test_batches_are_checked_side_by_side_with_the_same_verdicts(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    """More items than one batch, three batches at once: every item gets its own
    batch's verdict, whatever order the replies come back in."""
    from smriti_backend.summaries import evaluator

    alice = make_actor("alice")
    cid = create(client, alice)
    raw_id, segs = add_version(sessions, cid, TranscriptKind.RAW_ASR)
    add_summary(sessions, cid, raw_id, segs)
    llm = JudgeLLM()
    original = evaluator.BATCH
    evaluator.BATCH = 1  # three items: three batches
    try:
        rate = evaluate_summary(
            uuid.UUID(cid), sessions, LLMGateway(llm, PostgresSnapshotStore(sessions)), parallel=3
        )
    finally:
        evaluator.BATCH = original
    # The commitment's batch gets no verdict: asked again once.
    assert rate == pytest.approx(0.3333, abs=1e-3) and len(llm.calls) == 4
    with sessions() as db:
        assert {i.text: i.verdict for i in db.scalars(select(SummaryItem))} == {
            "Launch planning": "supported",
            "Launch in March": "partial",
            "Send the deck": "unsupported",
        }
