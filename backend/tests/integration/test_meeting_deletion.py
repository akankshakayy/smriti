"""Deleting a meeting (plan 13.2.5, 21.6): only its owner, after typing its title;
optionally through maker-checker; afterwards nothing about it can be found through
any endpoint, search, Q&A or the admin console, no row anywhere holds its text or
its id (except the audit trail and the file purge), and its files are gone.
Synthetic meetings only."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.actions.models import (
    ActionFollowUp,
    ActionPoint,
    ActionPointDependency,
    ActionPointMention,
)
from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.context.models import PinnedItem, PinnedItemType, Workspace
from smriti_backend.conversations import deletion
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.jobs import Job, JobStatus
from smriti_backend.notifications.models import Notification
from smriti_backend.qa.service import run_question
from smriti_backend.settings import Settings, get_settings
from smriti_backend.storage import LocalFileStorage
from smriti_backend.telemetry.events import EventType
from smriti_backend.telemetry.models import TelemetryEvent

from .conftest import Actor, MakeActor
from .test_qa import (  # noqa: F401  (fixtures)
    PromptAwareClient,
    answer_launch,
    ask,
    make_agent,
    no_network,
    plan_dmt,
    support_all,
    world,  # noqa: F811
    writer,
)
from .test_search import meeting

pytestmark = pytest.mark.integration

MARKER = "launch moves to March"  # said only in the meeting that gets deleted


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> LocalFileStorage:
    store = LocalFileStorage(tmp_path / "storage")
    monkeypatch.setattr(deletion, "get_storage", lambda: store)
    return store


@pytest.fixture
def full(
    world: dict,  # noqa: F811
    client: TestClient,
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> dict[str, Any]:
    """Alice's "Launch plan" with everything that can grow out of a meeting, plus
    "Later sync", another meeting of hers that refers back to it."""
    alice: Actor = world["alice"]
    cid: uuid.UUID = world["launch"]
    for key in ("audio/mic-1.wav", "audio/chunks/mic/000000-x.part", "transcripts/t/raw_asr.json"):
        storage.save(f"conversations/{cid}/{key}", b"synthetic")
    storage.save("conversations/other/audio/mic.wav", b"keep me")

    # A question answered from it (agent run, steps, snapshots with its chunks).
    asked = ask(client, alice, question="When is the DMT launch?")
    run_question(
        uuid.UUID(asked["id"]),
        sessions,
        make_agent(sessions, PromptAwareClient(plan_dmt, answer_launch, support_all)),
    )
    unrelated = ask(client, alice, question="Anything about hiring?")

    later_id = meeting(sessions, alice, "Later sync", 30, [("Speaker 1", "Hall booking is done")])
    with sessions.begin() as db:
        seg = str(
            db.scalars(
                select(TranscriptSegment.id).where(TranscriptSegment.conversation_id == cid)
            ).first()
        )
        origin = ActionPoint(
            title="Move the launch", origin_conversation_id=cid, evidence_segment_ids=[seg]
        )
        elsewhere = ActionPoint(
            title="Book the hall",
            origin_conversation_id=later_id,
            created_by=alice.id,
            evidence_segment_ids=[],
        )
        db.add_all([origin, elsewhere])
        db.flush()
        # The later meeting's action point waits on this one's; this meeting
        # mentions the later one's; the later meeting's follow-up check saw it.
        db.add(ActionPointDependency(action_point_id=elsewhere.id, blocked_by_id=origin.id))
        db.add(ActionPointMention(action_point_id=elsewhere.id, conversation_id=cid,
                                  kind="mentioned", segment_ids=[seg]))  # fmt: skip
        db.add(
            ActionFollowUp(
                conversation_id=later_id, transcript_id=_any_transcript(db, later_id),
                candidates=[{"id": str(origin.id), "title": "Move the launch"}], calls=[],
                dropped=[], proposals=0, mentions=0, dependencies=0,
            )
        )  # fmt: skip
        db.add(Notification(user_id=alice.id, kind="confirm_speakers", conversation_id=cid,
                            payload={"speaker_labels": ["Speaker 2"]}))  # fmt: skip
        db.add(Notification(user_id=alice.id, kind="dependency_update", conversation_id=None,
                            payload={"blocker_id": str(origin.id), "message": "x"}))  # fmt: skip
        db.add(TelemetryEvent(event_type=EventType.SUMMARY_ACCEPTED, user_id=alice.id,
                              conversation_id=cid, occurred_at=datetime.now(UTC),
                              properties={}))  # fmt: skip
        ws = Workspace(name="Launch team")
        db.add(ws)
        db.flush()
        db.add(PinnedItem(workspace_id=ws.id, item_type=PinnedItemType.CONVERSATION,
                          item_id=str(cid), pinned_by=alice.id))  # fmt: skip
        ids = {"origin": origin.id, "elsewhere": elsewhere.id, "later": later_id, "seg": seg}
    return {**world, **ids, "cid": cid, "question": asked["id"], "unrelated": unrelated["id"]}


def _any_transcript(db: Session, cid: uuid.UUID) -> uuid.UUID:
    return db.scalars(
        select(TranscriptSegment.transcript_id).where(TranscriptSegment.conversation_id == cid)
    ).first()  # type: ignore[return-value]


def delete(
    client: TestClient, actor: Actor, cid: object, title: str = "Launch plan"
) -> httpx.Response:
    return client.post(
        f"/conversations/{cid}/delete", json={"confirm_title": title}, headers=actor.headers
    )


def tables(db: Session) -> list[str]:
    return list(
        db.scalars(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
                "AND table_name <> 'alembic_version'"
            )
        )
    )


def rows_mentioning(db: Session, needle: str) -> dict[str, int]:
    found = {}
    for table in tables(db):
        n = db.scalar(
            text(f'SELECT count(*) FROM "{table}" t WHERE t::text ILIKE :n'), {"n": f"%{needle}%"}
        )
        if n:
            found[table] = n
    return found


# --- who may delete --------------------------------------------------------------


def test_only_the_owner_deletes_and_only_after_typing_the_title(
    full: dict, client: TestClient, sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    cid = full["cid"]
    co_owner = make_actor("olga")
    with sessions.begin() as db:
        db.add(
            ConversationAccess(conversation_id=cid, user_id=co_owner.id, level=AccessLevel.OWNER)
        )
        db.add(ConversationAccess(conversation_id=cid, user_id=full["bob"].id,
                                  level=AccessLevel.EDITOR))  # fmt: skip

    assert delete(client, full["carol"], cid).status_code == 404  # cannot see it
    assert delete(client, full["admin"], cid).status_code == 404  # admins: no content access
    assert delete(client, full["bob"], cid).status_code == 403  # editor
    assert delete(client, co_owner, cid).status_code == 403  # shared at owner level
    wrong = delete(client, full["alice"], cid, title="Launch")
    assert wrong.status_code == 422 and "title" in wrong.json()["detail"]
    with sessions() as db:
        assert db.get(Conversation, cid) is not None
        denied = db.scalars(
            select(AuditLog).where(
                AuditLog.action == AuditAction.DELETE, AuditLog.resource_id == str(cid)
            )
        ).all()
        # carol, the admin, the editor and the co-owner: every attempt is on record.
        assert [d.outcome.value for d in denied] == ["denied"] * 4


# --- what deletion removes ---------------------------------------------------------


def test_after_deletion_nothing_about_the_meeting_can_be_found(
    full: dict, client: TestClient, sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    alice, admin, cid = full["alice"], full["admin"], full["cid"]
    with sessions() as db:
        assert rows_mentioning(db, MARKER)  # the setup really holds its text
    found = client.get("/search", params={"q": "launch March"}, headers=alice.headers).json()
    assert str(cid) in {hit["conversation_id"] for hit in found["results"]}
    # Before: an admin with break-glass could read its snapshots (proves the
    # console check below would see them if they were left).
    reason = "Checking the deletion test end to end"
    r = client.post("/admin/break-glass", json={"conversation_id": str(cid), "reason": reason},
                    headers=admin.headers)  # fmt: skip
    assert r.status_code in (200, 201), r.text

    r = delete(client, alice, cid, title="  Launch plan ")
    assert r.status_code == 200 and r.json() == {"status": "deleted", "request_id": None}

    # Every endpoint: as if it never existed.
    h = alice.headers
    for path in ("", "/segments", "/summary", "/status", "/tracks", "/shares"):
        assert client.get(f"/conversations/{cid}{path}", headers=h).status_code == 404, path
    assert str(cid) not in client.get("/conversations", headers=h).text
    hits = client.get("/search", params={"q": "launch March"}, headers=h).json()["results"]
    assert all(hit["conversation_id"] != str(cid) for hit in hits)
    assert client.get(f"/questions/{full['question']}", headers=h).status_code == 404
    listed = client.get("/questions", headers=h).json()
    assert [q["id"] for q in listed] == [full["unrelated"]]  # the unrelated one stays
    points = client.get("/action-points", params={"mine": "false"}, headers=h).json()
    assert [p["title"] for p in points] == ["Book the hall"]
    [kept] = points
    assert kept["blocked_by"] == [] and kept["mentions"] == []
    assert client.get(f"/action-points/{full['origin']}", headers=h).status_code == 404
    assert client.get("/notifications", headers=h).json() == []
    # The admin console: no snapshot, run, event or approval about it.
    for path in ("/admin/snapshots", "/admin/agent-runs", "/admin/events", "/admin/approvals"):
        body = client.get(path, headers=admin.headers)
        assert body.status_code == 200, path
        assert str(cid) not in body.text and MARKER.lower() not in body.text.lower(), path

    with sessions() as db:
        # No row anywhere holds its words.
        assert rows_mentioning(db, MARKER) == {}
        assert rows_mentioning(db, "Launch plan") == {}
        # Its id survives only in the audit trail and the queued file purge.
        assert set(rows_mentioning(db, str(cid))) <= {"audit_log", "jobs"}
        for seg in [full["seg"], str(full["origin"])]:
            assert set(rows_mentioning(db, seg)) <= {"audit_log"}, seg
        [purge] = db.scalars(select(Job).where(Job.stage == "purge_files")).all()
        assert purge.payload == {"prefix": f"conversations/{cid}/"}
        assert purge.status == JobStatus.PENDING
        # The one entry about the deletion: who, which id, when; no content.
        [entry] = db.scalars(
            select(AuditLog).where(
                AuditLog.action == AuditAction.DELETE, AuditLog.resource_type == "conversation"
            )
        ).all()
        assert entry.actor_user_id == alice.id and entry.resource_id == str(cid)
        assert entry.details == {"meeting_id": str(cid)} and entry.occurred_at is not None
        # The other meeting and its action point are untouched.
        assert db.get(Conversation, full["later"]) is not None
        assert db.get(ActionPoint, full["elsewhere"]) is not None
        assert db.get(Conversation, full["secret"]) is not None
        assert db.scalars(select(PinnedItem)).all() == []
        assert db.scalars(select(Notification)).all() == []

    # Files: all of the meeting's are gone, nobody else's.
    assert not any(storage.exists(f"conversations/{cid}/{k}") for k in ("audio/mic-1.wav",
                   "audio/chunks/mic/000000-x.part", "transcripts/t/raw_asr.json"))  # fmt: skip
    assert storage.exists("conversations/other/audio/mic.wav")
    assert deletion.purge_files(f"conversations/{cid}/") == 0  # the job is a safe no-op


def test_deletion_waits_while_a_stage_runs_and_rolls_back_cleanly(
    full: dict, client: TestClient, sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    cid = full["cid"]
    with sessions.begin() as db:
        db.add(Job(stage="summarize", payload={"conversation_id": str(cid)}, conversation_id=cid,
                   status=JobStatus.RUNNING, attempts=1, max_attempts=3))  # fmt: skip
    r = delete(client, full["alice"], cid)
    assert r.status_code == 409 and "processed" in r.json()["detail"]
    with sessions() as db:
        assert db.get(Conversation, cid) is not None
    assert storage.exists(f"conversations/{cid}/audio/mic-1.wav")  # nothing purged


def test_with_maker_checker_an_admin_must_approve(
    full: dict, client: TestClient, sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    client.app.dependency_overrides[get_settings] = lambda: Settings(  # type: ignore[attr-defined]
        meeting_deletion_requires_approval=True
    )
    alice, admin, cid = full["alice"], full["admin"], full["cid"]
    r = delete(client, alice, cid)
    assert r.status_code == 202 and r.json()["status"] == "pending_approval"
    request_id = r.json()["request_id"]
    assert delete(client, alice, cid).json()["request_id"] == request_id  # one pending request
    assert client.get(f"/conversations/{cid}/deletion", headers=alice.headers).json() == {
        "status": "pending_approval", "request_id": request_id,
    }  # fmt: skip
    with sessions() as db:
        assert db.get(Conversation, cid) is not None  # nothing deleted yet
    assert storage.exists(f"conversations/{cid}/audio/mic-1.wav")

    listed = client.get("/admin/approval-requests", headers=admin.headers).json()
    [req] = [x for x in listed if x["id"] == request_id]
    assert req["kind"] == "meeting_deletion" and req["payload"] == {"conversation_id": str(cid)}
    decided = client.post(f"/admin/approval-requests/{request_id}/decision",
                          json={"decision": "approve"}, headers=admin.headers)  # fmt: skip
    assert decided.status_code == 200, decided.text
    assert decided.json()["result"] == {"deleted": True, "conversation_id": str(cid)}

    assert client.get(f"/conversations/{cid}", headers=alice.headers).status_code == 404
    assert not storage.exists(f"conversations/{cid}/audio/mic-1.wav")
    with sessions() as db:
        [entry] = db.scalars(
            select(AuditLog).where(
                AuditLog.action == AuditAction.DELETE, AuditLog.resource_type == "conversation"
            )
        ).all()
        assert entry.actor_user_id == alice.id
        assert entry.details == {"meeting_id": str(cid), "approved_by": str(admin.id),
                                 "approval_request_id": request_id}  # fmt: skip


def test_an_owner_cannot_approve_their_own_deletion(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
) -> None:
    client.app.dependency_overrides[get_settings] = lambda: Settings(  # type: ignore[attr-defined]
        meeting_deletion_requires_approval=True
    )
    boss = make_actor("boss", Role.ADMIN)
    with sessions.begin() as db:
        c = Conversation(title="Admin's own", owner_id=boss.id, meeting_type="in_room")
        db.add(c)
        db.flush()
        cid = c.id
    request_id = delete(client, boss, cid, title="Admin's own").json()["request_id"]
    r = client.post(f"/admin/approval-requests/{request_id}/decision",
                    json={"decision": "approve"}, headers=boss.headers)  # fmt: skip
    assert r.status_code == 403
    with sessions() as db:
        assert db.get(Conversation, cid) is not None


def test_every_table_that_belongs_to_a_meeting_cascades_from_it(
    sessions: sessionmaker[Session],
) -> None:
    """A guard for new tables: anything keyed to a meeting, a transcript version or
    a segment must go with it (CASCADE), or let go of it (SET NULL)."""
    with sessions() as db:
        rules = db.execute(
            text(
                """
                SELECT tc.table_name, kcu.column_name, ccu.table_name, rc.delete_rule
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                JOIN information_schema.constraint_column_usage ccu
                  ON ccu.constraint_name = tc.constraint_name
                JOIN information_schema.referential_constraints rc
                  ON rc.constraint_name = tc.constraint_name
                WHERE tc.constraint_type = 'FOREIGN KEY' AND ccu.table_name IN
                  ('conversations', 'transcripts', 'transcript_segments', 'action_points',
                   'summaries', 'summary_items', 'qa_questions', 'agent_runs', 'llm_snapshots')
                """
            )
        ).all()
    assert rules
    bad = [r for r in rules if r[3] not in ("CASCADE", "SET NULL")]
    assert bad == []
    to_meeting = [r for r in rules if r[2] == "conversations"]
    assert all(r[3] == "CASCADE" for r in to_meeting), to_meeting
