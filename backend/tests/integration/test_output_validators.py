"""Plan 6.4 on the API: summaries and answers stored before (or around) the PII
stage are scrubbed when read; a claim is shown only with citations the reader
can open; notifications go out through the channel guard. Synthetic data only."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.qa.models import Question, QuestionStatus
from smriti_backend.summaries.models import Summary, SummaryItem, SummaryItemKind

from .conftest import MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, bob = make_actor("alice"), make_actor("bob")
    root = make_actor("root", Role.ADMIN)
    mine = meeting(sessions, alice, "Mine", 20, [("Speaker 1", "Launch in March")])
    theirs = meeting(sessions, bob, "Theirs", 21, [("Speaker 1", "Budget cut")])
    with sessions() as db:
        seg = {
            cid: db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.conversation_id == cid)
            ).one()
            for cid in (mine, theirs)
        }
    return {"alice": alice, "root": root, "mine": mine, "theirs": theirs, "seg": seg}


def test_an_older_summary_with_pii_is_scrubbed_when_read(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    seg = world["seg"][world["mine"]]
    with sessions.begin() as db:
        summary = Summary(
            conversation_id=world["mine"], transcript_id=seg.transcript_id, model="m",
            prompt_version="summary-v1", raw_output_key="x",
        )  # fmt: skip
        db.add(summary)
        db.flush()
        db.add(
            SummaryItem(
                summary_id=summary.id, conversation_id=world["mine"],
                kind=SummaryItemKind.ACTION_ITEM, position=0,
                text="Call the vendor on 9876543210", owner="9876543210", due="Friday",
            )
        )  # fmt: skip
    body = client.get(
        f"/conversations/{world['mine']}/summary", headers=world["alice"].headers
    ).json()
    [item] = body["items"]
    assert (item["text"], item["owner"], item["due"]) == (
        "Call the vendor on [PHONE]", "[PHONE]", "Friday",
    )  # fmt: skip


def test_answers_are_scrubbed_and_show_only_openable_citations(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    mine, theirs = world["seg"][world["mine"]], world["seg"][world["theirs"]]
    qid = uuid.uuid4()
    with sessions.begin() as db:
        db.add(
            Question(
                id=qid, user_id=world["alice"].id, question="?", switches={"exclude": []},
                status=QuestionStatus.ANSWERED,
                claims=[
                    {"text": "Call 9876543210 about the launch", "refs": ["R1"],
                     "segment_ids": [str(mine.id)]},
                    {"text": "There was a budget cut", "refs": ["R2"],
                     "segment_ids": [str(theirs.id)]},
                ],
                sources=[], searches=[], dropped=[],
            )
        )  # fmt: skip
    got = client.get(f"/questions/{qid}", headers=world["alice"].headers).json()
    assert [c["text"] for c in got["claims"]] == ["Call [PHONE] about the launch"]


def test_notifications_leave_through_the_channel_guard(client: TestClient, world: dict) -> None:
    reason = "Owner asked us to call back on 9876543210 about this meeting"
    granted = client.post(
        "/admin/break-glass",
        json={"conversation_id": str(world["mine"]), "reason": reason},
        headers=world["root"].headers,
    )
    assert granted.status_code == 201
    [notice] = client.get("/notifications", headers=world["alice"].headers).json()
    assert notice["payload"]["reason"] == (
        "Owner asked us to call back on [PHONE] about this meeting"
    )
    assert notice["payload"]["kind"] == "break_glass_started"
