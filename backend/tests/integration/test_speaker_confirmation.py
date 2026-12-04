"""Plan 10.4: an action point is assigned only to a person named in the cited text,
the recorder ("Me"), or a speaker whose name a person confirmed. Otherwise the
assignment is "unconfirmed (Speaker 2)", stays pending, and the owner is asked to
confirm; confirming the name fills it in. Synthetic data only."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import SpeakerName
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.notifications.models import Notification
from smriti_backend.settings import Settings
from smriti_worker.actions import run_extraction

from .conftest import MakeActor
from .test_action_extraction import ActionsLLM
from .test_search import meeting

pytestmark = pytest.mark.integration

LINES = [
    ("Speaker 2", "I will prepare the vendor list by Friday"),
    ("Me", "I'll send the contract tomorrow"),
    ("Speaker 3", "Main pricing sheet update kar dunga"),
]
EXTRACT = {
    "action_points": [
        {  # the LLM guesses a name that is not said: never used
            "title": "Prepare the vendor list",
            "citations": ["S1"],
            "assignees": [{"name": "Rahul", "speaker": "Speaker 2", "citations": ["S1"]}],
        },
        {"title": "Send the contract", "citations": ["S2"],
         "assignees": [{"name": None, "speaker": "Me", "citations": ["S2"]}]},
        {"title": "Update the pricing sheet", "citations": ["S3"],
         "assignees": [{"name": None, "speaker": "Speaker 3", "citations": ["S3"]}]},
    ]
}  # fmt: skip


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, priya, anil = make_actor("alice"), make_actor("priya"), make_actor("anil")
    with sessions.begin() as db:
        db.get(User, priya.id).display_name = "Priya Sharma"  # type: ignore[union-attr]
        db.get(User, anil.id).display_name = "Anil Kumar"  # type: ignore[union-attr]
    cid = meeting(sessions, alice, "Vendors", 20, LINES)
    with sessions.begin() as db:  # Speaker 3 was already named by the owner
        db.add(
            SpeakerName(conversation_id=cid, speaker_label="Speaker 3", display_name="Anil Kumar")
        )
    llm = ActionsLLM(EXTRACT)
    run_extraction(cid, sessions, LLMGateway(llm, PostgresSnapshotStore(sessions)), Settings())
    return {"alice": alice, "priya": priya, "anil": anil, "cid": cid}


def assignees(sessions: sessionmaker[Session]) -> dict[str, ActionPointAssignee]:
    with sessions() as db:
        rows = db.execute(
            select(ActionPoint.title, ActionPointAssignee).join(
                ActionPointAssignee, ActionPointAssignee.action_point_id == ActionPoint.id
            )
        ).all()
        return {title: a for title, a in rows}


def test_only_named_recorder_or_confirmed_speakers_are_assigned(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    got = assignees(sessions)
    vendor, contract, pricing = (
        got["Prepare the vendor list"], got["Send the contract"], got["Update the pricing sheet"],
    )  # fmt: skip
    # Speaker 2 is not confirmed and "Rahul" is not said: no name is invented.
    assert (vendor.display_name, vendor.confirmed, vendor.user_id) == (
        "unconfirmed (Speaker 2)", False, None,
    )  # fmt: skip
    assert vendor.status.value == "pending" and vendor.speaker_label == "Speaker 2"
    # "Me" is the recorder: the meeting's owner.
    assert (contract.confirmed, contract.user_id) == (True, world["alice"].id)
    # Speaker 3 was confirmed as Anil Kumar, a Smriti user: linked.
    assert (pricing.display_name, pricing.confirmed, pricing.user_id) == (
        "Anil Kumar", True, world["anil"].id,
    )  # fmt: skip


def test_the_owner_is_asked_to_confirm_and_the_unconfirmed_assignment_cannot_move(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice = world["alice"]
    [notice] = [
        n for n in client.get("/notifications", headers=alice.headers).json()
        if n["kind"] == "confirm_speakers"
    ]  # fmt: skip
    assert notice["payload"]["speaker_labels"] == ["Speaker 2"]
    assert len(notice["payload"]["action_point_ids"]) == 1
    vendor = assignees(sessions)["Prepare the vendor list"]
    moved = client.patch(
        f"/action-points/{vendor.action_point_id}/assignees/{vendor.id}",
        json={"status": "done"}, headers=alice.headers,
    )  # fmt: skip
    assert moved.status_code == 409 and "unconfirmed" in moved.json()["detail"]


def test_confirming_the_speaker_fills_in_the_assignee(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    alice, priya = world["alice"], world["priya"]
    named = client.put(
        f"/conversations/{world['cid']}/speakers/Speaker 2",
        json={"display_name": "Priya Sharma"}, headers=alice.headers,
    )  # fmt: skip
    assert named.status_code == 200
    vendor = assignees(sessions)["Prepare the vendor list"]
    assert (vendor.display_name, vendor.confirmed, vendor.user_id) == (
        "Priya Sharma", True, priya.id,
    )  # fmt: skip
    # Priya now sees her action point and can move her own assignment.
    mine = client.get("/action-points", params={"mine": True}, headers=priya.headers).json()
    assert [p["title"] for p in mine] == ["Prepare the vendor list"]
    moved = client.patch(
        f"/action-points/{vendor.action_point_id}/assignees/{vendor.id}",
        json={"status": "in_progress"}, headers=priya.headers,
    )  # fmt: skip
    assert moved.status_code == 200 and moved.json()["status"] == "in_progress"
    with sessions() as db:
        # Naming goes through the speaker editor (10.14): one audited edit.
        speaker = db.scalars(select(AuditLog).where(AuditLog.resource_type == "speaker")).one()
        assert speaker.details["kind"] == "rename" and speaker.details["assignees_changed"] == 1
        filled = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "action_point",
                AuditLog.action == "edit",
            )
        ).all()
        assert any((a.details or {}).get("follows_speaker") == "Speaker 2" for a in filled)


def test_no_notification_when_every_assignee_is_confirmed(
    make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    bob = make_actor("bob")
    cid = meeting(sessions, bob, "Solo", 21, [("Me", "I'll send the contract tomorrow")])
    extract = {"action_points": [EXTRACT["action_points"][1] | {"citations": ["S1"],
               "assignees": [{"speaker": "Me", "citations": ["S1"]}]}]}  # fmt: skip
    run_extraction(
        cid, sessions, LLMGateway(ActionsLLM(extract), PostgresSnapshotStore(sessions)), Settings()
    )
    with sessions() as db:
        assert db.scalars(select(Notification).where(Notification.user_id == bob.id)).all() == []


def test_naming_a_speaker_does_not_run_the_llm_stages_again(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    """10.34: a name only changes who a label is, not what was said, so no summary,
    action point extraction or check is queued again (no tokens spent); readers show the
    name through speaker_names."""
    from smriti_backend.jobs.models import Job

    def llm_jobs() -> list[str]:
        with sessions() as db:
            return sorted(
                db.scalars(
                    select(Job.stage).where(
                        Job.stage.in_(
                            ["summarize", "evaluate_summary", "extract_actions", "follow_up"]
                        )
                    )
                )
            )

    before = llm_jobs()
    for label, name in (("Speaker 2", "Priya Sharma"), ("Speaker 3", "Anil K")):
        r = client.put(
            f"/conversations/{world['cid']}/speakers/{label}",
            json={"display_name": name}, headers=world["alice"].headers,
        )  # fmt: skip
        assert r.status_code == 200
    assert llm_jobs() == before
